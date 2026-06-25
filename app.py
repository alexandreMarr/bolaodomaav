import streamlit as st
import sqlite3
import requests
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import hashlib
import os

APP_TITLE = "Bolão Copa 2026"
DB_PATH = Path("bolao_copa_2026.db")
TZ = ZoneInfo("America/Porto_Velho")

# -----------------------------
# Banco
# -----------------------------
def db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def now_local():
    return datetime.now(TZ)


def parse_dt(value: str):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ)
    except Exception:
        return None


def fmt_dt(value):
    dt = parse_dt(value)
    return dt.strftime("%d/%m/%Y %H:%M") if dt else "-"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def init_db():
    con = db(); cur = con.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY,
        value TEXT
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS participants(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        extra_points INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS matches(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        api_source TEXT,
        api_id TEXT,
        home_team TEXT NOT NULL,
        away_team TEXT NOT NULL,
        match_time TEXT NOT NULL,
        status TEXT DEFAULT 'SCHEDULED',
        home_score INTEGER,
        away_score INTEGER,
        stage TEXT,
        last_sync TEXT,
        UNIQUE(api_source, api_id)
    )""")
    cur.execute("""
    CREATE TABLE IF NOT EXISTS bets(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        participant_id INTEGER NOT NULL,
        match_id INTEGER NOT NULL,
        home_guess INTEGER NOT NULL,
        away_guess INTEGER NOT NULL,
        points INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(participant_id, match_id),
        FOREIGN KEY(participant_id) REFERENCES participants(id),
        FOREIGN KEY(match_id) REFERENCES matches(id)
    )""")
    defaults = {
        "admin_password_hash": sha("admin123"),
        "api_provider": "football-data.org",
        "football_data_token": "",
        "points_exact": "5",
        "points_result": "3",
        "points_goal_diff": "1",
        "auto_recalc": "1",
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    con.commit(); con.close()


def get_setting(key, default=""):
    con = db(); row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone(); con.close()
    return row["value"] if row else default


def set_setting(key, value):
    con = db(); con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, str(value))); con.commit(); con.close()


def query(sql, params=()):
    con = db(); rows = con.execute(sql, params).fetchall(); con.close(); return rows


def execute(sql, params=()):
    con = db(); cur = con.execute(sql, params); con.commit(); last = cur.lastrowid; con.close(); return last

# -----------------------------
# Pontuação
# -----------------------------
def outcome(a, b):
    if a is None or b is None: return None
    return "H" if a > b else "A" if a < b else "D"


def calc_points(bet_home, bet_away, score_home, score_away):
    if score_home is None or score_away is None:
        return 0
    pe = int(get_setting("points_exact", "5"))
    pr = int(get_setting("points_result", "3"))
    pd = int(get_setting("points_goal_diff", "1"))
    if bet_home == score_home and bet_away == score_away:
        return pe
    if outcome(bet_home, bet_away) == outcome(score_home, score_away):
        return pr
    if (bet_home - bet_away) == (score_home - score_away):
        return pd
    return 0


def recalc_all():
    rows = query("""
        SELECT b.id, b.home_guess, b.away_guess, m.home_score, m.away_score, m.status
        FROM bets b JOIN matches m ON m.id=b.match_id
    """)
    con = db()
    for r in rows:
        status = (r["status"] or "").upper()
        if status in ["FINISHED", "AWARDED", "AFTER_EXTRA_TIME", "PENALTY_SHOOTOUT"] or (r["home_score"] is not None and r["away_score"] is not None):
            pts = calc_points(r["home_guess"], r["away_guess"], r["home_score"], r["away_score"])
        else:
            pts = 0
        con.execute("UPDATE bets SET points=? WHERE id=?", (pts, r["id"]))
    con.commit(); con.close()

# -----------------------------
# API football-data.org
# -----------------------------
def sync_football_data():
    token = get_setting("football_data_token", "").strip()
    if not token:
        return False, "Informe sua chave da API football-data.org na área Admin > API."

    url = "https://api.football-data.org/v4/competitions/WC/matches?season=2026"
    headers = {"X-Auth-Token": token}
    try:
        resp = requests.get(url, headers=headers, timeout=25)
    except Exception as e:
        return False, f"Erro de conexão com a API: {e}"

    if resp.status_code != 200:
        return False, f"API retornou HTTP {resp.status_code}: {resp.text[:300]}"

    data = resp.json()
    matches = data.get("matches", [])
    con = db(); cur = con.cursor()
    count_insert = 0; count_update = 0

    for m in matches:
        api_id = str(m.get("id"))
        home = (m.get("homeTeam") or {}).get("name") or "A definir"
        away = (m.get("awayTeam") or {}).get("name") or "A definir"
        utc_date = m.get("utcDate")
        dt = parse_dt(utc_date)
        match_time = dt.isoformat() if dt else utc_date
        status = m.get("status") or "SCHEDULED"
        stage = m.get("stage") or m.get("group") or ""
        score = m.get("score") or {}
        full = score.get("fullTime") or {}
        home_score = full.get("home")
        away_score = full.get("away")

        exists = cur.execute("SELECT id FROM matches WHERE api_source='football-data.org' AND api_id=?", (api_id,)).fetchone()
        if exists:
            cur.execute("""
                UPDATE matches SET home_team=?, away_team=?, match_time=?, status=?, home_score=?, away_score=?, stage=?, last_sync=?
                WHERE api_source='football-data.org' AND api_id=?
            """, (home, away, match_time, status, home_score, away_score, stage, now_local().isoformat(), api_id))
            count_update += 1
        else:
            cur.execute("""
                INSERT INTO matches(api_source, api_id, home_team, away_team, match_time, status, home_score, away_score, stage, last_sync)
                VALUES('football-data.org',?,?,?,?,?,?,?,?,?)
            """, (api_id, home, away, match_time, status, home_score, away_score, stage, now_local().isoformat()))
            count_insert += 1

    con.commit(); con.close()
    recalc_all()
    return True, f"Sincronização concluída: {count_insert} jogos novos e {count_update} atualizados."

# -----------------------------
# UI helpers
# -----------------------------
def login_admin():
    with st.sidebar:
        st.markdown("### 🔐 Admin")
        if st.session_state.get("admin"):
            st.success("Admin logado")
            if st.button("Sair do admin"):
                st.session_state.admin = False
                st.rerun()
        else:
            pwd = st.text_input("Senha admin", type="password")
            if st.button("Entrar"):
                if sha(pwd) == get_setting("admin_password_hash"):
                    st.session_state.admin = True
                    st.rerun()
                else:
                    st.error("Senha incorreta")


def match_locked(match_time):
    dt = parse_dt(match_time)
    return bool(dt and now_local() >= dt)


def score_text(m):
    if m["home_score"] is None or m["away_score"] is None:
        return "x"
    return f"{m['home_score']} x {m['away_score']}"

# -----------------------------
# Páginas
# -----------------------------
def page_palpite():
    st.header("⚽ Fazer Palpite")
    name = st.text_input("Seu nome", placeholder="Ex.: Alexandre")
    if st.button("Cadastrar / Entrar") and name.strip():
        try:
            execute("INSERT OR IGNORE INTO participants(name, created_at) VALUES(?,?)", (name.strip(), now_local().isoformat()))
            st.session_state.participant_name = name.strip()
            st.success("Participante selecionado.")
        except Exception as e:
            st.error(str(e))

    current_name = st.session_state.get("participant_name", name.strip())
    if not current_name:
        st.info("Digite seu nome para apostar.")
        return

    p = query("SELECT * FROM participants WHERE name=?", (current_name,))
    if not p:
        st.info("Clique em Cadastrar / Entrar.")
        return
    p = p[0]

    matches = query("SELECT * FROM matches ORDER BY match_time")
    if not matches:
        st.warning("Nenhum jogo cadastrado ainda.")
        return

    open_matches = [m for m in matches if not match_locked(m["match_time"])]
    if not open_matches:
        st.warning("Não há jogos abertos para palpite no momento.")
        return

    labels = {m["id"]: f"{fmt_dt(m['match_time'])} - {m['home_team']} x {m['away_team']}" for m in open_matches}
    selected = st.selectbox("Jogo", list(labels.keys()), format_func=lambda x: labels[x])
    old = query("SELECT * FROM bets WHERE participant_id=? AND match_id=?", (p["id"], selected))

    c1, c2 = st.columns(2)
    with c1:
        gh = st.number_input("Gols mandante", min_value=0, max_value=30, value=int(old[0]["home_guess"]) if old else 0)
    with c2:
        ga = st.number_input("Gols visitante", min_value=0, max_value=30, value=int(old[0]["away_guess"]) if old else 0)

    if st.button("Salvar palpite", type="primary"):
        m = query("SELECT * FROM matches WHERE id=?", (selected,))[0]
        if match_locked(m["match_time"]):
            st.error("Esse jogo já começou. Não é mais possível apostar.")
        else:
            if old:
                execute("UPDATE bets SET home_guess=?, away_guess=?, updated_at=? WHERE id=?", (gh, ga, now_local().isoformat(), old[0]["id"]))
            else:
                execute("INSERT INTO bets(participant_id, match_id, home_guess, away_guess, created_at, updated_at) VALUES(?,?,?,?,?,?)", (p["id"], selected, gh, ga, now_local().isoformat(), now_local().isoformat()))
            st.success("Palpite salvo!")

    st.subheader("Meus palpites")
    bets = query("""
        SELECT m.home_team, m.away_team, m.match_time, m.home_score, m.away_score, b.home_guess, b.away_guess, b.points
        FROM bets b JOIN matches m ON m.id=b.match_id
        WHERE b.participant_id=? ORDER BY m.match_time
    """, (p["id"],))
    if bets:
        st.dataframe([dict(r) | {"jogo": f"{r['home_team']} x {r['away_team']}", "data": fmt_dt(r["match_time"]), "palpite": f"{r['home_guess']} x {r['away_guess']}", "resultado": score_text(r)} for r in bets], use_container_width=True)


def page_ranking():
    st.header("🏆 Ranking")
    if get_setting("auto_recalc", "1") == "1":
        recalc_all()
    rows = query("""
        SELECT p.name, p.extra_points, COALESCE(SUM(b.points),0) AS bet_points,
               COALESCE(SUM(b.points),0)+p.extra_points AS total,
               COUNT(b.id) AS palpites
        FROM participants p LEFT JOIN bets b ON b.participant_id=p.id
        GROUP BY p.id ORDER BY total DESC, bet_points DESC, p.name
    """)
    if not rows:
        st.info("Sem participantes ainda.")
        return
    data = []
    for i, r in enumerate(rows, start=1):
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else ""
        data.append({"Posição": f"{i} {medal}", "Nome": r["name"], "Pontos palpites": r["bet_points"], "Pontos admin": r["extra_points"], "Total": r["total"], "Palpites": r["palpites"]})
    st.dataframe(data, use_container_width=True, hide_index=True)


def page_jogos():
    st.header("📅 Jogos e Resultados")
    matches = query("SELECT * FROM matches ORDER BY match_time")
    if not matches:
        st.info("Nenhum jogo cadastrado.")
        return
    data = []
    for m in matches:
        data.append({"Data": fmt_dt(m["match_time"]), "Jogo": f"{m['home_team']} x {m['away_team']}", "Placar": score_text(m), "Status": m["status"], "Fase": m["stage"] or "", "Fonte": m["api_source"] or "Manual"})
    st.dataframe(data, use_container_width=True, hide_index=True)


def page_admin():
    st.header("⚙️ Administração")
    if not st.session_state.get("admin"):
        st.warning("Entre como admin na barra lateral.")
        return

    tab1, tab2, tab3, tab4, tab5 = st.tabs(["API", "Jogos", "Participantes", "Pontuação", "Reset"])

    with tab1:
        st.subheader("Modo híbrido: API + Manual")
        st.info("Use a API para puxar jogos/resultados. Se faltar algo, corrija manualmente na aba Jogos.")
        token = st.text_input("Chave football-data.org", value=get_setting("football_data_token", ""), type="password")
        if st.button("Salvar chave"):
            set_setting("football_data_token", token.strip())
            st.success("Chave salva.")
        if st.button("Sincronizar jogos/resultados agora", type="primary"):
            ok, msg = sync_football_data()
            st.success(msg) if ok else st.error(msg)
        st.caption("Recomendado: criar conta grátis em football-data.org. A Copa do Mundo aparece no free tier. Se a API ainda não retornar todos os jogos, cadastre manualmente.")

    with tab2:
        st.subheader("Cadastrar jogo manual")
        c1, c2 = st.columns(2)
        home = c1.text_input("Mandante")
        away = c2.text_input("Visitante")
        date = c1.date_input("Data")
        time = c2.time_input("Horário")
        stage = st.text_input("Fase / Grupo", placeholder="Grupo A, Oitavas...")
        if st.button("Adicionar jogo manual"):
            dt = datetime.combine(date, time).replace(tzinfo=TZ)
            execute("INSERT INTO matches(api_source, api_id, home_team, away_team, match_time, status, stage) VALUES(NULL,NULL,?,?,?,?,?)", (home.strip(), away.strip(), dt.isoformat(), "SCHEDULED", stage.strip()))
            st.success("Jogo cadastrado.")
            st.rerun()

        st.subheader("Editar resultados")
        matches = query("SELECT * FROM matches ORDER BY match_time")
        for m in matches:
            with st.expander(f"{fmt_dt(m['match_time'])} - {m['home_team']} x {m['away_team']} | {score_text(m)}"):
                c1, c2, c3 = st.columns(3)
                sh = c1.number_input("Gols mandante", 0, 50, int(m["home_score"] or 0), key=f"sh{m['id']}")
                sa = c2.number_input("Gols visitante", 0, 50, int(m["away_score"] or 0), key=f"sa{m['id']}")
                status = c3.selectbox("Status", ["SCHEDULED", "LIVE", "PAUSED", "FINISHED", "POSTPONED", "CANCELED"], index=["SCHEDULED", "LIVE", "PAUSED", "FINISHED", "POSTPONED", "CANCELED"].index(m["status"] if m["status"] in ["SCHEDULED", "LIVE", "PAUSED", "FINISHED", "POSTPONED", "CANCELED"] else "SCHEDULED"), key=f"st{m['id']}")
                if st.button("Salvar resultado", key=f"save{m['id']}"):
                    execute("UPDATE matches SET home_score=?, away_score=?, status=?, last_sync=? WHERE id=?", (sh, sa, status, now_local().isoformat(), m["id"]))
                    recalc_all(); st.success("Resultado salvo e ranking recalculado."); st.rerun()
                if st.button("Excluir jogo", key=f"del{m['id']}"):
                    execute("DELETE FROM bets WHERE match_id=?", (m["id"],)); execute("DELETE FROM matches WHERE id=?", (m["id"],)); st.warning("Jogo excluído."); st.rerun()

    with tab3:
        st.subheader("Participantes e pontos extras")
        parts = query("SELECT * FROM participants ORDER BY name")
        for p in parts:
            c1, c2, c3 = st.columns([3,1,1])
            c1.write(p["name"])
            pts = c2.number_input("Pts", value=int(p["extra_points"]), key=f"pts{p['id']}")
            if c3.button("Salvar", key=f"savep{p['id']}"):
                execute("UPDATE participants SET extra_points=? WHERE id=?", (pts, p["id"])); st.success("Salvo"); st.rerun()

    with tab4:
        st.subheader("Regras de pontuação")
        pe = st.number_input("Placar exato", value=int(get_setting("points_exact", "5")))
        pr = st.number_input("Acertou vencedor/empate", value=int(get_setting("points_result", "3")))
        pd = st.number_input("Acertou saldo de gols, mas errou vencedor", value=int(get_setting("points_goal_diff", "1")))
        auto = st.checkbox("Recalcular automaticamente ao abrir ranking", value=get_setting("auto_recalc", "1") == "1")
        if st.button("Salvar regras"):
            set_setting("points_exact", pe); set_setting("points_result", pr); set_setting("points_goal_diff", pd); set_setting("auto_recalc", "1" if auto else "0")
            recalc_all(); st.success("Regras salvas.")
        if st.button("Recalcular agora"):
            recalc_all(); st.success("Ranking recalculado.")

    with tab5:
        st.error("Cuidado: essa área apaga dados.")
        if st.button("Resetar apenas palpites"):
            execute("DELETE FROM bets"); st.warning("Palpites apagados.")
        if st.button("Resetar tudo: jogos, participantes e palpites"):
            con = db(); con.execute("DELETE FROM bets"); con.execute("DELETE FROM matches"); con.execute("DELETE FROM participants"); con.commit(); con.close(); st.warning("Sistema zerado.")
        new_pwd = st.text_input("Nova senha admin", type="password")
        if st.button("Alterar senha admin") and new_pwd:
            set_setting("admin_password_hash", sha(new_pwd)); st.success("Senha alterada.")

# -----------------------------
# Main
# -----------------------------
def main():
    init_db()
    st.set_page_config(page_title=APP_TITLE, page_icon="⚽", layout="wide")
    st.title("⚽ Bolão Copa do Mundo 2026")
    st.caption("Modo híbrido: API automática + controle manual do admin")
    login_admin()

    page = st.sidebar.radio("Menu", ["Palpites", "Ranking", "Jogos", "Admin"])
    if page == "Palpites": page_palpite()
    elif page == "Ranking": page_ranking()
    elif page == "Jogos": page_jogos()
    elif page == "Admin": page_admin()

if __name__ == "__main__":
    main()
