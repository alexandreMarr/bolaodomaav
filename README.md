# Bolão Copa 2026 - Streamlit Híbrido

App de palpites com modo manual + integração por API.

## Rodar

```bash
pip install -r requirements.txt
streamlit run app.py
```

Se o Windows não reconhecer `streamlit`:

```bash
py -m streamlit run app.py
```

## API gratuita / quase gratuita

O app usa por padrão a API do football-data.org, que possui World Cup no free tier.
Crie uma conta grátis e cole sua chave na aba Admin > API.

Endpoint usado:
`https://api.football-data.org/v4/competitions/WC/matches?season=2026`

## Admin

Senha inicial: `admin123`

Depois altere dentro da área Admin.
