#!/usr/bin/env python3
"""Byg Numinas migreringsfil (kanonisk zip) ud fra export/ fra `python3 dinero2numina.py export`.

  python3 build_migration.py 2026-01-01   # datoen hvorfra firmaet allerede bogfører i Numina (numina_books_from)

Kun hele regnskabsår før datoen kommer med. Kontoplanen mappes ind på Numinas egen (chart mode "numina"):
account_map.csv (source_account_number,target_account_number) skal dække hver Dinero-konto med posteringer
eller saldo. Mangler der rækker, skrives account_map.draft.csv, og scriptet stopper.
Bruger også vouchers.json (fra `dinero2numina.py vouchers`), hvis den findes, til leverandør pr. købsbilag.
Output: migration.zip + build_report.txt. Scriptet sender intet nogen steder hen.
"""
import csv, io, json, os, re, sys, zipfile
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
# Dineros standardkontoplan. Ret her, hvis firmaet bruger andre numre.
SYSTEM = {53000: "debtors", 63000: "creditors", 60020: "retained_earnings", 64100: "vat_payable",
          64000: "sales_vat", 64060: "purchase_vat", 55000: "bank"}
DEBTORS, CREDITORS = 53000, 63000
# Konti Dinero tømmer ved årsskiftet over i en anden: momskonti -> momsafregning, årets tilgang/afskrivning -> saldo primo
OPENING_TRANSFER = {64000: 64100, 64020: 64100, 64040: 64100, 64060: 64100, 51020: 51000, 51060: 51000}
# "Betaling af Køb 113", "Betaling af #Husleje - Køb 37", "Kursdifference på køb 12", "Betaling af Faktura - Faktura 39"
PAYMENT = re.compile(r"(?:betaling|kursdifference)\b.*?\b(faktura|kreditnota|køb)\b\D{0,3}(\d+)", re.I)
CREDITS = re.compile(r"Kreditering af faktura\D*?(\d+)", re.I)
# Dinero-momskode -> Numinas betydning (std_vat_code m.m. fra Numinas migreringsguide); konti i Dineros standardplan
_EU = dict(rate="25", vat_type="purchase_tax", account_number=64060, calculation_basis="net")
VAT = {"U25": dict(rate="25", vat_type="sales_dk", account_number=64000, calculation_basis="gross", std_vat_code="S1"),
       "I25": dict(rate="25", vat_type="purchase_tax", account_number=64060, calculation_basis="gross", std_vat_code="K1"),
       "REP": dict(rate="5.26316", vat_type="purchase_tax", account_number=64060, calculation_basis="gross", std_vat_code="K25A"),
       "IEUY": dict(_EU, contra_account_number=64040, counter_vat_type="outgoing_foreign_services", supplementary_type="a_services", std_vat_code="K-EU-Y-1"),
       "IEUV": dict(_EU, contra_account_number=64020, counter_vat_type="outgoing_foreign_goods", supplementary_type="a_goods", std_vat_code="K-EU-V-1"),
       "IVY": dict(_EU, contra_account_number=64040, counter_vat_type="outgoing_foreign_services", std_vat_code="K-%EU-Y-1"),
       "IVV": dict(_EU, contra_account_number=64020, counter_vat_type="outgoing_foreign_goods", std_vat_code="K-%EU-V-1"),
       "UEUY": dict(rate="0", vat_type="reverse_charge_sales", account_number=64000, calculation_basis="gross", supplementary_type="b_services", std_vat_code="S3"),
       "UEUV": dict(rate="0", vat_type="reverse_charge_sales", account_number=64000, calculation_basis="gross", supplementary_type="b_goods", std_vat_code="S2"),
       "UVY": dict(rate="0", vat_type="reverse_charge_sales", account_number=64000, calculation_basis="gross", supplementary_type="c", std_vat_code="S5"),
       "UVV": dict(rate="0", vat_type="reverse_charge_sales", account_number=64000, calculation_basis="gross", supplementary_type="c", std_vat_code="S4")}
SRC = ["source_file", "source_sheet", "source_row"]
COLS = {
    "accounts.csv": ["account_number", "name", "account_type", "system_account_type", "is_liquidity_account",
                     "opening_transfer_account_number"] + SRC,
    "account_map.csv": ["source_account_number", "target_account_number", "reason", "target_name",
                        "target_account_type", "target_account_category"],
    "contacts.csv": ["contact_ref", "name", "is_customer", "is_vendor", "cvr", "vat_number", "ean", "country_code", "email",
                     "phone", "address_street", "address_zip", "address_city", "attn_person", "default_currency",
                     "language", "payment_terms_days"] + SRC,
    "transactions.csv": ["transaction_ref", "date", "text", "kind", "voucher_ref", "contact_ref", "reverses_ref"] + SRC,
    "postings.csv": ["transaction_ref", "line_no", "account_number", "amount", "currency", "amount_in_base_currency",
                     "vat_code", "is_vat_line", "contact_ref", "voucher_ref", "text"] + SRC,
    "vat_codes.csv": ["code", "name", "rate", "vat_type", "account_number", "contra_account_number", "counter_vat_type",
                      "supplementary_type", "calculation_basis", "std_vat_code"] + SRC,
    "vouchers.csv": ["voucher_ref", "type", "voucher_number", "date", "due_date", "contact_ref", "file_name"] + SRC,
    "trial_balance.csv": ["period_end", "account_number", "balance"] + SRC,
}


def g(d, *names):
    """Første ikke-tomme felt, uanset store/små bogstaver (REST giver PascalCase, MCP camelCase)."""
    low = {k.lower(): v for k, v in d.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return v
    return None


def kr(cents):
    return f"{cents / 100:.2f}"


def klass(vt):
    t = vt.lower()
    if any(w in t for w in ("purchase", "køb", "supplier", "leverandør")):
        return "other"
    if "credit" in t or "kredit" in t:
        return "sales_credit_note"
    if any(w in t for w in ("invoice", "faktura", "sales", "salg")):
        return "sales_invoice"
    return "other"


def walk_amounts(x):
    """(kontonummer, beløb) fra en saldobalance, uanset hvordan Dinero har pakket den ind."""
    if isinstance(x, list):
        for v in x:
            yield from walk_amounts(v)
    elif isinstance(x, dict):
        n, a = g(x, "AccountNumber", "Number"), g(x, "Amount", "Balance")
        if n is not None and a is not None and str(n).isdigit():
            yield int(n), round(float(a) * 100)
        else:
            for v in x.values():
                yield from walk_amounts(v)


def build(base, books_from):
    exp = os.path.join(base, "export")

    def load(name, default=None):
        p = os.path.join(exp, name)
        if not os.path.exists(p):
            if default is None:
                sys.exit(f"Mangler export/{name} – kør: python3 dinero2numina.py export")
            return default
        return json.load(open(p))

    errors, notes = [], []
    years = []
    for y in load("years.json"):
        name, start, end = str(g(y, "Name")), str(g(y, "FromDate"))[:10], str(g(y, "ToDate"))[:10]
        if end < books_from:
            years.append((name, start, end))
        elif start < books_from:
            errors.append(f"Regnskabsår {name} ({start}–{end}) krydser {books_from}; kun hele år før kan flyttes")
    years.sort(key=lambda t: t[1])
    if not years:
        sys.exit(f"Ingen regnskabsår slutter før {books_from}")

    docs = defaultdict(list)  # (Invoice|CreditNote, nummer) -> salgsdokumenter
    for kind, fname in (("Invoice", "invoices.json"), ("CreditNote", "creditnotes.json")):
        for i, d in enumerate(load(fname, []), 1):
            if g(d, "Number") is not None:  # kladder har intet nummer
                docs[(kind, int(g(d, "Number")))].append(
                    {"date": str(g(d, "Date"))[:10], "due": str(g(d, "PaymentDate") or "")[:10], "contact": g(d, "ContactGuid"),
                     "contact_name": g(d, "ContactName"), "text": str(g(d, "Description") or ""), "src": fname, "row": i})

    def year_of(date):
        return next((i for i, (_, s, e) in enumerate(years) if s <= date <= e), None)

    def doc(kind, num, yi, strict=False):
        ds = docs.get((kind, num), [])
        return next((d for d in ds if year_of(d["date"]) == yi), None if strict or not ds else ds[0])

    contacts = {str(g(c, "ContactGuid")).lower(): (i, c) for i, c in enumerate(load("contacts.json", []), 1)}
    purchase_contact = {}  # (år-index, bilagsnummer) -> ContactGuid, fra vouchers.json
    vp = os.path.join(base, "vouchers.json")
    for v in (json.load(open(vp)).values() if os.path.exists(vp) else []):
        if v.get("voucherNumber") and v.get("contactGuid") and v.get("voucherDate"):
            purchase_contact[(year_of(v["voucherDate"][:10]), int(v["voucherNumber"]))] = v["contactGuid"]

    # --- posteringer grupperet pr. bilag: (år, bilagstype, nummer) ---
    groups, acct_names = defaultdict(list), {}
    for yi, (name, start, end) in enumerate(years):
        for r, e in enumerate(load(f"entries_{name}.json"), 1):
            if str(g(e, "EntryType", "Type") or "").lower() == "primo":
                continue  # Numina fører saldi frem selv
            date = str(g(e, "Date"))[:10]
            if not start <= date <= end:
                continue
            num = g(e, "VoucherNumber")
            num = int(num) if num is not None else None
            vt = g(e, "VoucherType")
            if not vt:  # shortcut: uden bilagstype skelnes salg fra andre bilag på nummer + dato; et købsbilag med
                        # samme nummer og dato som en faktura havner på fakturaen. Hent export via REST, som har typen.
                vt = next((k for k in ("Invoice", "CreditNote") if any(d["date"] == date for d in docs.get((k, num), []))), "Bilag")
            acct = int(g(e, "AccountNumber"))
            acct_names.setdefault(acct, g(e, "AccountName") or "")
            groups[(yi, str(vt), num if num is not None else date)].append(
                {"account": acct, "date": date, "text": str(g(e, "Description", "Text") or "").strip(),
                 "cents": round(float(g(e, "Amount")) * 100), "vat": str(g(e, "VatCode") or ""),
                 "vat_name": str(g(e, "VatType") or ""), "contact": g(e, "ContactGuid"), "src": f"entries_{name}.json", "row": r})

    # --- bilag og transaktioner ---
    vouchers, txs, vidx = {}, [], defaultdict(list)
    for (yi, vt, num), lines in sorted(groups.items(), key=lambda kv: (kv[0][0], min(l["date"] for l in kv[1]), kv[0][1], str(kv[0][2]))):
        cl, d = klass(vt), None
        if cl != "other":  # Dinero kalder både fakturaer og kreditnotaer "Sales"; de deler nummerserie
            if doc("CreditNote", num, yi, True) and not doc("Invoice", num, yi, True):
                cl = "sales_credit_note"
            elif doc("Invoice", num, yi, True):
                cl = "sales_invoice"
            d = doc("Invoice" if cl == "sales_invoice" else "CreditNote", num, yi)
        vref = f"{years[yi][0]}:{vt}:{num}" if isinstance(num, int) else None  # ultimo-posteringer har intet bilag
        contact = next((l["contact"] for l in lines if l["contact"]), None) or (d and d["contact"]) or purchase_contact.get((yi, num))
        if cl != "other" and not d:
            notes.append(f"{vref}: salgsbilag uden faktura/kreditnota i export")
        if vref:
            vouchers[vref] = {"voucher_ref": vref, "type": "" if cl == "other" else cl,
                              "voucher_number": num, "date": min(l["date"] for l in lines),
                              "due_date": (d["due"] if cl == "sales_invoice" and d else ""), "contact_ref": contact or "",
                              "file_name": "", "source_file": lines[0]["src"], "source_sheet": "", "source_row": lines[0]["row"]}
            vidx[(cl, num)].append((yi, vref, {l["account"] for l in lines}))
        dates = sorted({l["date"] for l in lines})
        parts = [[l for l in lines if l["date"] == dt] for dt in dates]
        if len(parts) > 1 and any(sum(l["cents"] for l in p) for p in parts):
            parts = [lines]  # ét bilag, der kun balancerer samlet: én transaktion på første dato
        for p in parts:
            tref = (vref or f"{years[yi][0]}:{vt}:{p[0]['date']}") + (f":{p[0]['date']}" if vref and len(parts) > 1 else "")
            if sum(l["cents"] for l in p):
                errors.append(f"{tref} balancerer ikke ({kr(sum(l['cents'] for l in p))})")
            txs.append((tref, yi, cl, vref, contact, d, sorted(p, key=lambda l: l["row"])))

    open_bal = defaultdict(int)  # (konto, bilag) -> åbent beløb, opdateres kronologisk

    def settles(kind, n, acct, yi, own, cents):
        """Bilaget en betaling peger på: samme nummer, ikke senere år; helst det, betalingen lukker, ellers et åbent."""
        cls = ["other"] if acct == CREDITORS or kind == "køb" else ["sales_invoice" if kind == "faktura" else "sales_credit_note"]
        cands = [(y, v) for c in cls for y, v, accts in vidx.get((c, n), []) if y <= yi and v != own and acct in accts]
        for pick in ([c for c in cands if open_bal[(acct, c[1])] == -cents], [c for c in cands if open_bal[(acct, c[1])]], cands):
            if pick:
                return max(pick)[1]
        return None

    postings, transactions, used_contacts, unlinked = [], [], defaultdict(set), 0
    vat_used = {}
    for tref, yi, cl, vref, contact, d, lines in txs:
        text = next((l["text"] for l in lines if PAYMENT.search(l["text"])), None) or next((l["text"] for l in lines if l["text"]), "Bilag")
        refs = {m.groups()[0].lower()[:1] + m.group(2) for m in (PAYMENT.search(l["text"]) for l in lines) if m}
        transactions.append({"transaction_ref": tref, "date": min(l["date"] for l in lines),
                             "text": text, "kind": "regular", "voucher_ref": vref or "", "contact_ref": contact or "", "reverses_ref": "",
                             "source_file": lines[0]["src"], "source_sheet": "", "source_row": lines[0]["row"]})
        if contact:
            used_contacts[contact].add("customer" if cl != "other" else "vendor")
        for n, l in enumerate(lines, 1):
            link, lcontact = "", ""
            if l["account"] in (DEBTORS, CREDITORS):
                # en linje uden egen henvisning (fx "Betalingsgebyr") følger bilagets eneste henvisning
                m = PAYMENT.search(l["text"]) or (PAYMENT.search(text) if len(refs) == 1 else None)
                c = CREDITS.search(d["text"]) if cl == "sales_credit_note" and d else None
                if m and cl == "other":
                    link = settles(m.group(1).lower(), int(m.group(2)), l["account"], yi, vref, l["cents"]) or ""
                elif c and l["account"] == DEBTORS:  # kreditnotaens debitorlinje på fakturaen, den krediterer
                    link = settles("faktura", int(c.group(1)), DEBTORS, yi, vref, l["cents"]) or ""
                open_bal[(l["account"], link or vref)] += l["cents"]
                if cl == "other" and not link and any(SYSTEM.get(x["account"]) == "bank" for x in lines):
                    unlinked += 1  # en betaling (rører banken), som Numina vil vise som ukoblet
                lcontact = vouchers[link]["contact_ref"] if link else (contact or "")
            vat = l["vat"] if l["account"] not in (DEBTORS, CREDITORS) and SYSTEM.get(l["account"]) != "bank" else ""
            if vat:
                vat_used.setdefault(vat, l)
            postings.append({"transaction_ref": tref, "line_no": n, "account_number": l["account"], "amount": kr(l["cents"]),
                             "currency": "DKK", "amount_in_base_currency": kr(l["cents"]), "vat_code": vat,
                             "is_vat_line": str(bool(vat) and l["account"] in (VAT.get(vat, {}).get("account_number"),
                                                                             VAT.get(vat, {}).get("contra_account_number"))).lower(),
                             "contact_ref": lcontact, "voucher_ref": link, "text": l["text"],
                             "source_file": l["src"], "source_sheet": "", "source_row": l["row"]})

    errors += [f"Ukendt momskode {c} ({l['vat_name']}) – tilføj den i VAT øverst i build_migration.py" for c, l in vat_used.items() if c not in VAT]

    # --- kontakter: kun dem bilagene bruger ---
    doc_contacts = {d["contact"]: d for ds in docs.values() for d in ds if d["contact"]}
    contact_rows = []
    for guid, roles in sorted(used_contacts.items()):
        i, c = contacts.get(str(guid).lower(), (None, None))
        row = dict.fromkeys(COLS["contacts.csv"], "")
        row.update(contact_ref=guid, is_customer=str("customer" in roles).lower(), is_vendor=str("vendor" in roles).lower())
        if c:
            country = str(g(c, "CountryKey") or "").upper()
            vat = re.sub(r"\D", "", str(g(c, "VatNumber") or ""))
            ean = re.sub(r"\D", "", str(g(c, "EanNumber") or ""))
            lang = str(g(c, "PreferredInvoiceLanguageKey") or "").lower()
            cur = str(g(c, "PreferredInvoiceCurrencyKey") or "").upper()
            net = str(g(c, "PaymentConditionType") or "").lower() in ("netto", "net")
            row.update(name=g(c, "Name") or guid, country_code=country if len(country) == 2 else "",
                       cvr=vat if len(vat) == 8 and country in ("", "DK") else "",
                       vat_number="" if len(vat) == 8 and country in ("", "DK") else str(g(c, "VatNumber") or ""),
                       ean=ean if len(ean) == 13 else "", email=g(c, "Email") or "", phone=g(c, "Phone") or "",
                       address_street=g(c, "Street") or "", address_zip=g(c, "ZipCode") or "", address_city=g(c, "City") or "",
                       attn_person=g(c, "AttPerson") or "", language=lang if lang in ("da", "en", "de") else "",
                       default_currency=cur if len(cur) == 3 else "",
                       payment_terms_days=g(c, "PaymentConditionNumberOfDays") if net else "",
                       source_file="contacts.json", source_row=i)
        elif guid in doc_contacts:  # slettet kontakt: navnet fra fakturaen (kontaktfelter på rækken)
            d = doc_contacts[guid]
            row.update(name=d["contact_name"] or guid, source_file=d["src"], source_row=d["row"])
        else:
            notes.append(f"Kontakt {guid} findes ikke i export – fjernet fra bilagene")
            for r in vouchers.values():
                r["contact_ref"] = "" if r["contact_ref"] == guid else r["contact_ref"]
            for r in transactions + postings:
                r["contact_ref"] = "" if r["contact_ref"] == guid else r["contact_ref"]
            continue
        contact_rows.append(row)

    # --- saldobalance pr. årsafslutning ---
    known = {int(g(a, "AccountNumber")) for a in load("accounts.json", []) if g(a, "AccountNumber") is not None}
    known |= {p["account_number"] for p in postings} | set(SYSTEM) | set(OPENING_TRANSFER.values())
    tb = []
    for name, start, end in years:
        for n, cents in walk_amounts(load(f"saldo_{name}.json")):
            if cents and n in known:  # saldobalancen har også overskrifter og sumkonti (fx 999, 1998)
                tb.append({"period_end": end, "account_number": n, "balance": kr(cents),
                           "source_file": f"saldo_{name}.json", "source_sheet": "", "source_row": ""})
    if not tb:
        notes.append("Ingen saldobalance fundet – valideringen beviser så kun formatet, ikke tallene")

    # --- kontoplan og mapping ---
    for i, a in enumerate(load("accounts.json", []), 1):
        if g(a, "AccountNumber") is not None:
            acct_names[int(g(a, "AccountNumber"))] = g(a, "Name") or acct_names.get(int(g(a, "AccountNumber")), "")
    need = sorted({p["account_number"] for p in postings} | {t["account_number"] for t in tb})
    accounts = []
    for n in sorted(set(need) | {a for a, t in SYSTEM.items() if t in ("debtors", "creditors", "retained_earnings")}
                    | {OPENING_TRANSFER[a] for a in need if a in OPENING_TRANSFER}):
        accounts.append({"account_number": n, "name": acct_names.get(n) or f"Konto {n}",
                         # shortcut: Dinero holder resultatkonti under 50000; ret, hvis en egen konto bryder mønstret
                         "account_type": "profitAndLoss" if n < 50000 else "status",
                         "system_account_type": SYSTEM.get(n, ""), "is_liquidity_account": "true" if SYSTEM.get(n) == "bank" else "",
                         "opening_transfer_account_number": OPENING_TRANSFER.get(n, ""),
                         "source_file": "accounts.json", "source_sheet": "", "source_row": ""})
    amap = {}
    mp = os.path.join(base, "account_map.csv")
    if os.path.exists(mp):
        amap = {int(r["source_account_number"]): r for r in csv.DictReader(open(mp, encoding="utf-8")) if r.get("source_account_number")}
    missing = [n for n in need if not str(amap.get(n, {}).get("target_account_number") or "").strip()]
    if missing:
        with open(os.path.join(base, "account_map.draft.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["source_account_number", "source_name", "target_account_number", "reason"])
            for n in need:
                w.writerow([n, acct_names.get(n, ""), (amap.get(n) or {}).get("target_account_number", ""), (amap.get(n) or {}).get("reason", "")])
        errors.append(f"{len(missing)} konti mangler i account_map.csv (fx {missing[:8]}) – udfyld account_map.draft.csv og gem som account_map.csv")
    amap_rows = [{k: (amap.get(n) or {}).get(k, "") for k in COLS["account_map.csv"]} | {"source_account_number": n} for n in need]

    # --- afstemning som Numina laver den: posteringer + fremførsel mod Dineros saldobalance pr. årsafslutning ---
    retained = next(a for a, t in SYSTEM.items() if t == "retained_earnings")
    tx_date, tb_by = {t["transaction_ref"]: t["date"] for t in transactions}, defaultdict(dict)
    for t in tb:
        tb_by[t["period_end"]][t["account_number"]] = round(float(t["balance"]) * 100)
    carry, diffs = defaultdict(int), []
    for name, start, end in years:
        for a, b in OPENING_TRANSFER.items():
            carry[b] += carry.pop(a, 0)
        pl = defaultdict(int)
        for p in postings:
            if start <= tx_date[p["transaction_ref"]] <= end:
                (pl if p["account_number"] < 50000 else carry)[p["account_number"]] += round(float(p["amount"]) * 100)
        mine = {a: v for a, v in list(carry.items()) + list(pl.items()) if v}
        if tb_by.get(end):
            diffs += [f"{end} konto {a}: posteringer {kr(mine.get(a, 0))}, Dinero {kr(tb_by[end].get(a, 0))}"
                      for a in sorted(set(mine) | set(tb_by[end])) if mine.get(a, 0) != tb_by[end].get(a, 0)]
        carry[retained] += sum(pl.values())

    manifest = {"format_version": 1, "source_system": "Dinero", "chart": {"mode": "numina", "template": "company_std"},
                "scope": {"opening_balance": False, "open_items": True, "history": True, "vouchers": False},
                "fiscal_years": [{"start": s, "end": e, "closed": False} for _, s, e in years],  # ingen primo fra Dinero
                "opening_date": years[0][1]}

    report = [f"Regnskabsår: {', '.join(n for n, _, _ in years)}",
              f"Transaktioner: {len(transactions)}, posteringer: {len(postings)}, bilag: {len(vouchers)}, kontakter: {len(contact_rows)}",
              f"Saldobalance-linjer: {len(tb)}, konti: {len(accounts)}",
              f"Debitor-/kreditorlinjer på betalinger uden kobling til faktura/køb: {unlinked}",
              f"Afvigelser mod Dineros saldobalance: {len(diffs)}"]
    report += [f"AFSTEMNING: {x}" for x in diffs]
    report += [f"FEJL: {e}" for e in errors] + [f"NOTE: {n}" for n in notes[:200]]
    open(os.path.join(base, "build_report.txt"), "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report[:5] + [r for r in report if r.startswith(("FEJL", "AFSTEMNING"))][:20]))
    if errors:
        print("Ingen zip skrevet – se build_report.txt")
        return 1

    vat_rows = [dict(VAT[c], code=c, name=l["vat_name"] or c, source_file=l["src"], source_sheet="", source_row=l["row"])
                for c, l in sorted(vat_used.items()) if c in VAT]
    tables = {"accounts.csv": accounts, "account_map.csv": amap_rows, "contacts.csv": contact_rows, "vat_codes.csv": vat_rows,
              "transactions.csv": transactions, "postings.csv": postings, "vouchers.csv": list(vouchers.values()),
              "trial_balance.csv": tb}
    out = os.path.join(base, "migration.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False))
        for fname, rows in tables.items():
            if rows:
                buf = io.StringIO()
                w = csv.DictWriter(buf, fieldnames=COLS[fname], lineterminator="\n", extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
                z.writestr(fname, buf.getvalue())
    size = os.path.getsize(out)
    print(f"migration.zip skrevet ({size / 1e6:.1f} MB){' – OVER 10 MB, Numina afviser den' if size > 10e6 else ''}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sys.argv[1]):
        sys.exit(__doc__)
    sys.exit(build(HERE, sys.argv[1]))
