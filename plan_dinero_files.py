#!/usr/bin/env python3
"""Kobl Dinero-filer direkte på Numinas tomme bilag efter en migrering med build_migration.py.

  python3 plan_dinero_files.py numina_missing.json   # -> attach_items.json + attach_todo.txt

numina_missing.json: alle sider fra mcp__Numina__list_missing_attachment_files flettet til én liste.
Hver Dinero-postering bærer sin FileGuid, så et bilag findes på (regnskabsår, bilagsnummer, dato) –
ingen OCR-matchning. Salgsbilag får Dineros egen PDF fra files/salg/ (dinero2numina.py salgspdf).
attach_todo.txt har én linje pr. bilag: "<attachment_id> | <filnavn> | <content_type>" til
mcp__Numina__create_attachment_file_upload_link. Upload derefter med upload_tokens.py.
"""
import collections, glob, json, os, sys, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
CT = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}


def clean(name, ext):
    """Kort, pænt filnavn: Dinero har tit gemt UTF-8 som latin-1 ("NÃ¸rreport"), og navnet skal gentages præcist."""
    try:
        name = name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    stem = name[: -len(ext) - 1] if name.lower().endswith("." + ext) else name
    # kun ASCII: Numina koder ikke-ASCII i upload-tokenet anderledes, så et genskabt token ikke passer
    for a, b in (("æ", "ae"), ("ø", "oe"), ("å", "aa"), ("Æ", "Ae"), ("Ø", "Oe"), ("Å", "Aa")):
        stem = stem.replace(a, b)
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    return " ".join(stem.split())[:60].strip() + "." + ext


def plan(base, missing):
    files = {f["fileGuid"]: f for f in json.load(open(os.path.join(base, "files.json")))}
    vouchers = collections.defaultdict(list)  # (år, nummer, dato) -> [(bilagstype, tekst, fileGuids)]
    for fn in glob.glob(os.path.join(base, "export", "entries_*.json")):
        year = os.path.basename(fn)[8:-5]
        by = collections.defaultdict(list)
        for e in json.load(open(fn)):
            if e.get("VoucherNumber") is not None:
                by[(e["VoucherType"], e["VoucherNumber"])].append(e)
        for (vt, n), ls in by.items():
            vouchers[(year, n, min(e["Date"][:10] for e in ls))].append(
                (vt, next((e["Description"] for e in ls if e["Description"]), ""), {e["FileGuid"] for e in ls if e.get("FileGuid")}))
    items, unmatched = [], 0
    for m in missing:
        cands = vouchers.get((m["booked_accounting_year"], m["attachment_number"], m["date"]), [])
        if len(cands) > 1:
            cands = [c for c in cands if c[1] == m["text"]] or cands
        if len(cands) != 1:
            unmatched += 1
            continue
        vt, _, guids = cands[0]
        known = sorted(g for g in guids if g in files)
        if len(known) == 1:
            f = files[known[0]]
            ext = (f.get("extension") or "").lower().lstrip(".")
            src = f"files/{f['fileGuid']}__{f['name']}"
            name = f["name"] if f["name"].lower().endswith("." + ext) else f"{f['name']}.{ext}"  # fx "bilag-116-26-september-19"
        elif vt == "Sales" and guids:  # Dineros egen faktura-PDF ligger ikke i filarkivet
            name = next((n for n in (f"Faktura-{m['attachment_number']}.pdf", f"Kreditnota-{m['attachment_number']}.pdf")
                         if os.path.exists(os.path.join(base, "files", "salg", n))), None)
            if not name:
                continue
            src = f"files/salg/{name}"
        else:
            continue  # ingen fil i Dinero (betalinger, løn ...) eller flere filer, som kræver fletning
        ext = name.rsplit(".", 1)[-1].lower()
        if ext in CT and os.path.exists(os.path.join(base, src)):
            items.append({"attach_to": m["attachment_id"], "attachment_number": m["attachment_number"],
                          "year": m["booked_accounting_year"], "src": src, "file_name": clean(name, ext), "content_type": CT[ext]})
    json.dump(items, open(os.path.join(base, "attach_items.json"), "w"), ensure_ascii=False, indent=1)
    with open(os.path.join(base, "attach_todo.txt"), "w") as f:
        f.writelines(f"{i['attach_to']} | {i['file_name']} | {i['content_type']}\n" for i in items)
    print(f"{len(items)} bilag får en fil; {unmatched} kunne ikke findes entydigt")
    return items


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    plan(HERE, json.load(open(sys.argv[1])))
