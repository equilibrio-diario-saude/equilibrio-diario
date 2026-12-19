"""Conexão ÚNICA da conta TikTok (OAuth oficial). Só usa a biblioteca padrão do Python; nada é salvo em disco.

    python tools/tiktok_auth.py

1) Cole o Client key -> o programa mostra um link; abra, entre com a conta do projeto e autorize.
2) A página de retorno mostra um código; cole aqui junto com o Client secret.
3) O programa mostra o refresh token: salve no GitHub Secret TIKTOK_REFRESH_TOKEN.
"""
import getpass
import json
import secrets
import urllib.parse
import urllib.request
import webbrowser

SCOPES = "user.info.basic,video.upload"  # só rascunhos (modo inbox)
REDIRECT = "https://equilibrio-diario-saude.github.io/equilibrio-diario/callback.html"


def main() -> None:
    client_key = input("Client key: ").strip()
    url = "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode({
        "client_key": client_key, "scope": SCOPES, "response_type": "code",
        "redirect_uri": REDIRECT, "state": secrets.token_urlsafe(16)})
    print("\nAbrindo o navegador. Se não abrir, copie este link:\n" + url + "\n")
    webbrowser.open(url)
    code = urllib.parse.unquote(input("Código mostrado na página: ").strip())
    client_secret = getpass.getpass("Client secret (não aparece ao digitar): ").strip()
    data = urllib.parse.urlencode({
        "client_key": client_key, "client_secret": client_secret, "code": code,
        "grant_type": "authorization_code", "redirect_uri": REDIRECT}).encode()
    req = urllib.request.Request("https://open.tiktokapis.com/v2/oauth/token/", data=data,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        d = json.loads(e.read() or b"{}")
    if "refresh_token" not in d:
        print("\nFalhou:", d.get("error_description") or d)
        return
    print("\nOK! Permissões:", d.get("scope"), "| válido por", int(d.get("refresh_expires_in", 0)) // 86400, "dias")
    print("Copie a linha abaixo para o GitHub Secret TIKTOK_REFRESH_TOKEN:\n")
    print(d["refresh_token"])


if __name__ == "__main__":
    main()
