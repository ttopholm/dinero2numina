#!/usr/bin/env python3
"""Upload filer til tomme Numina-bilag ud fra en token-fil.

  python3 upload_tokens.py tokens_3.txt

Hver linje: "<attachment_id> <token>" (token = delen efter /mcp/uploads/ i upload_url, eller hele URL'en),
eller kort "<attachment_id> <expires_at> <signatur>" (expires_at som tal eller ISO-tid): tokenet er base64url(kompakt JSON) + "." + signatur, så
resten genskabes fra én fuld token i token_template.txt og bilagets filnavn i attach_items.json.
Filen findes i attach_items.json (plan_dinero_files.py). Links udløber efter 10 minutter, så kør straks.
Resultatet skrives til <tokenfil>.done.json, så flere kan køre samtidig uden at overskrive hinanden.
Numina afviser et bilag, der allerede har sin fil, så en gentagelse erstatter aldrig noget.
"""
import base64, datetime, json, os, sys, urllib.error
from dinero2numina import HERE, post_file

BASE = "https://api.numina.app/mcp/uploads/"


def rebuild(template, attachment_id, file_name, expires_at, sig):
    """Samme bytes som Numina signerer: kompakt JSON i fast nøglerækkefølge, base64url uden padding."""
    p = template.split("/")[-1].split(".")[0]
    payload = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    if "T" in str(expires_at):  # expires_at som Numina skriver den, fx 2026-12-12T20:47:18.908Z
        expires_at = datetime.datetime.fromisoformat(expires_at.replace("Z", "+00:00")).timestamp()
    payload.update(attachmentId=attachment_id, fileName=file_name, expiresAt=int(float(expires_at)))
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=") + "." + sig


def main(src):
    items = {i["attach_to"]: i for i in json.load(open(os.path.join(HERE, "attach_items.json")))}
    done_p = os.path.join(HERE, src + ".done.json")
    done = json.load(open(done_p)) if os.path.exists(done_p) else {}
    tp = os.path.join(HERE, "token_template.txt")
    template = open(tp).read().strip() if os.path.exists(tp) else None
    ok = fail = 0
    for line in open(os.path.join(HERE, src)):
        if not line.strip():
            continue
        parts = line.split()
        a = parts[0]
        tok = rebuild(template, a, items[a]["file_name"], parts[1], parts[2]) if len(parts) == 3 else parts[1]
        if done.get(a, {}).get("ok"):
            continue
        it = items[a]
        try:
            res = post_file(tok if tok.startswith("http") else BASE + tok, os.path.join(HERE, it["src"]), it["content_type"])
            done[a] = {"ok": True, "file": it["file_name"], "result": res}; ok += 1
        except urllib.error.HTTPError as e:
            body = e.read()[:200].decode(errors="replace")
            done[a] = {"ok": "already has" in body, "error": e.code, "body": body}; fail += 1
            print(f"FEJL {e.code} bilag {it['year']}/{it['attachment_number']}: {body}")
        json.dump(done, open(done_p, "w"), indent=1, ensure_ascii=False)
    print(f"{src}: {ok} uploadet, {fail} fejlede")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
