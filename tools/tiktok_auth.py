"""Autorização ÚNICA da conta TikTok (OAuth oficial). Rode no seu computador; nada é salvo em disco.

1) python tools/tiktok_auth.py url        -> abra o link, faça login na conta do projeto e autorize
2) a página de retorno mostra o "code"; então:
   python tools/tiktok_auth.py exchange
3) copie o refresh_token exibido para o GitHub Secret TIKTOK_REFRESH_TOKEN
"""
import getpass
import secrets
import sys
import urllib.parse

import requests

SCOPES = "user.info.basic,video.upload"  # só rascunhos (modo inbox)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("url", "exchange"):
        print(__doc__)
        return
    client_key = input("TIKTOK_CLIENT_KEY: ").strip()
    redirect = input("Redirect URI cadastrada (ex.: https://SEU_USUARIO.github.io/REPO/callback.html): ").strip()
    if sys.argv[1] == "url":
        q = urllib.parse.urlencode({"client_key": client_key, "scope": SCOPES, "response_type": "code",
                                    "redirect_uri": redirect, "state": secrets.token_urlsafe(16)})
        print("\nAbra no navegador:\nhttps://www.tiktok.com/v2/auth/authorize/?" + q)
        return
    client_secret = getpass.getpass("TIKTOK_CLIENT_SECRET (oculto): ").strip()
    code = urllib.parse.unquote(input("code recebido: ").strip())
    r = requests.post("https://open.tiktokapis.com/v2/oauth/token/", timeout=30, data={
        "client_key": client_key, "client_secret": client_secret, "code": code,
        "grant_type": "authorization_code", "redirect_uri": redirect},
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    d = r.json()
    if "refresh_token" not in d:
        print("Falhou:", d)
        return
    print("\nescopos:", d.get("scope"), "| refresh válido por", int(d.get("refresh_expires_in", 0)) // 86400, "dias")
    print("Salve como GitHub Secret TIKTOK_REFRESH_TOKEN:\n" + d["refresh_token"])


if __name__ == "__main__":
    main()
