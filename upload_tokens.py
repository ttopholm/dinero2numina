#!/usr/bin/env python3
"""Upload filer til tomme Numina-bilag ud fra en token-fil.

  python3 upload_tokens.py tokens_3.txt

Hver linje: "<attachment_id> <token>" (token = delen efter /mcp/uploads/ i upload_url, eller hele URL'en).
Filen findes i attach_items.json (plan_dinero_files.py). Links udløber efter 10 minutter, så kør straks.
Resultatet skrives til <tokenfil>.done.json, så flere kan køre samtidig uden at overskrive hinanden.
Numina afviser et bilag, der allerede har sin fil, så en gentagelse erstatter aldrig noget.
"""
import json, os, sys, urllib.error
from dinero2numina import HERE, post_file

BASE = "https://api.numina.app/mcp/uploads/"


def main(src):
    items = {i["attach_to"]: i for i in json.load(open(os.path.join(HERE, "attach_items.json")))}
    done_p = os.path.join(HERE, src + ".done.json")
    done = json.load(open(done_p)) if os.path.exists(done_p) else {}
    ok = fail = 0
    for line in open(os.path.join(HERE, src)):
        if not line.strip():
            continue
        a, tok = line.split()[:2]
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
