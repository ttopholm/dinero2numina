#!/usr/bin/env python3
"""Selvtest af build_migration.py på et lille, opdigtet Dinero-export. Kør: python3 test_build_migration.py"""
import csv, io, json, os, tempfile, zipfile
from build_migration import build


def e(num, vt, acct, date, text, amount, typ="Normal", vat=""):
    return {"VoucherNumber": num, "VoucherType": vt, "AccountNumber": acct, "AccountName": f"K{acct}", "VatCode": vat,
            "Date": date + "T00:00:00", "Description": text, "Amount": amount, "Type": typ}


def write(d, name, data):
    json.dump(data, open(os.path.join(d, name), "w"))


with tempfile.TemporaryDirectory() as base:
    exp = os.path.join(base, "export"); os.makedirs(exp)
    write(exp, "years.json", [{"Name": "2016-2017", "FromDate": "2016-08-16", "ToDate": "2017-12-31"},
                              {"Name": "2018", "FromDate": "2018-01-01", "ToDate": "2018-12-31"},
                              {"Name": "2026", "FromDate": "2026-01-01", "ToDate": "2026-12-31"}])
    write(exp, "entries_2016-2017.json", [
        e(5, "Sales", 1000, "2017-12-20", "konsulenttimer", -1000, vat="U25"),
        e(5, "Sales", 64000, "2017-12-20", "konsulenttimer", -250, vat="U25"),
        e(5, "Sales", 53000, "2017-12-20", "konsulenttimer", 1250),
        e(5, "Purchases", 7320, "2017-12-21", "#Software", 80, vat="I25"), e(5, "Purchases", 64060, "2017-12-21", "#Software", 20, vat="I25"),
        e(5, "Purchases", 63000, "2017-12-21", "#Software", -100),
        e(1, "Manual", 55000, "2016-08-16", "primo", 500, typ="Primo"), e(1, "Manual", 60000, "2016-08-16", "primo", -500, typ="Primo")])
    write(exp, "entries_2018.json", [
        e(2, "manuel", 53000, "2018-01-10", "Betalingsgebyr", -10), e(2, "manuel", 7220, "2018-01-10", "Betalingsgebyr", 10),
        e(2, "manuel", 55000, "2018-01-10", "Betaling af Faktura 5", 1240), e(2, "manuel", 53000, "2018-01-10", "Betaling af Faktura 5", -1240),
        e(3, "manuel", 55000, "2018-01-11", "Betaling af #Software - Køb 5", -100), e(3, "manuel", 63000, "2018-01-11", "Betaling af #Software - Køb 5", 100),
        e(4, "manuel", 55000, "2018-02-01", "Indbetaling uden tekst", 10), e(4, "manuel", 53000, "2018-02-01", "Indbetaling uden tekst", -10)])
    write(exp, "saldo_2016-2017.json", {"lines": [{"accountNumber": a, "amount": x} for a, x in
                                                 ((999, -1000), (1000, -1000), (7320, 80), (53000, 1250), (63000, -100), (64000, -250), (64060, 20))]})
    # Dinero fører momskonti over i momsafregning og resultatet over i overført resultat ved årsskiftet
    write(exp, "saldo_2018.json", [{"AccountNumber": a, "Amount": x} for a, x in ((55000, 1150), (53000, -10), (7220, 10), (60020, -920), (64100, -230))])
    write(exp, "invoices.json", [{"Number": 5, "Date": "2017-12-20", "PaymentDate": "2018-01-19", "ContactGuid": "c-kunde", "ContactName": "Kunde ApS"},
                                 {"Date": "2017-12-01", "ContactGuid": "c-kunde"}])  # kladde uden nummer
    write(exp, "contacts.json", [{"ContactGuid": "c-kunde", "Name": "Kunde ApS", "CountryKey": "DK", "VatNumber": "DK12345678",
                                  "PaymentConditionType": "Netto", "PaymentConditionNumberOfDays": 30}])
    write(exp, "accounts.json", [{"AccountNumber": 53000, "Name": "Debitorer"}])
    json.dump({"g1": {"voucherNumber": 5, "voucherDate": "2017-12-21", "contactGuid": "c-lev"}}, open(os.path.join(base, "vouchers.json"), "w"))

    assert build(base, "2026-01-01") == 1, "skal stoppe uden account_map.csv"
    draft = list(csv.DictReader(open(os.path.join(base, "account_map.draft.csv"))))
    assert {int(r["source_account_number"]) for r in draft} == {1000, 7220, 7320, 53000, 55000, 60020, 63000, 64000, 64060, 64100}
    with open(os.path.join(base, "account_map.csv"), "w") as f:
        f.write("source_account_number,target_account_number\n" + "".join(f"{r['source_account_number']},{9000}\n" for r in draft))
    assert build(base, "2026-01-01") == 0

    z = zipfile.ZipFile(os.path.join(base, "migration.zip"))
    t = {n: list(csv.DictReader(io.StringIO(z.read(n).decode()))) for n in z.namelist() if n.endswith(".csv")}
    m = json.loads(z.read("manifest.json"))
    assert [y["end"] for y in m["fiscal_years"]] == ["2017-12-31", "2018-12-31"] and m["opening_date"] == "2016-08-16"
    assert not any("primo" in p["text"] for p in t["postings.csv"]), "Dinero-primo skal ikke med"
    by_tx = {}
    for p in t["postings.csv"]:
        by_tx[p["transaction_ref"]] = by_tx.get(p["transaction_ref"], 0) + round(float(p["amount"]) * 100)
    assert all(v == 0 for v in by_tx.values()), by_tx
    # faktura 5 og køb 5 samme år er to bilag
    v = {r["voucher_ref"]: r for r in t["vouchers.csv"]}
    assert v["2016-2017:Sales:5"]["type"] == "sales_invoice" and v["2016-2017:Sales:5"]["due_date"] == "2018-01-19"
    assert v["2016-2017:Sales:5"]["contact_ref"] == "c-kunde" and v["2016-2017:Purchases:5"]["type"] == ""
    # betalinger lægges på det bilag, de betaler – også på tværs af år
    debs = [p for p in t["postings.csv"] if p["transaction_ref"] == "2018:manuel:2" and p["account_number"] == "53000"]
    assert {p["voucher_ref"] for p in debs} == {"2016-2017:Sales:5"}, "gebyrlinjen følger betalingen"
    deb = debs[0]
    kre = next(p for p in t["postings.csv"] if p["transaction_ref"] == "2018:manuel:3" and p["account_number"] == "63000")
    assert deb["voucher_ref"] == "2016-2017:Sales:5" and deb["contact_ref"] == "c-kunde"
    assert kre["voucher_ref"] == "2016-2017:Purchases:5", kre
    assert {r["code"] for r in t["vat_codes.csv"]} == {"U25", "I25"}
    vl = {p["account_number"]: p for p in t["postings.csv"] if p["transaction_ref"] == "2016-2017:Sales:5"}
    assert vl["64000"]["is_vat_line"] == "true" and vl["1000"]["is_vat_line"] == "false" and vl["53000"]["vat_code"] == ""
    c = {r["contact_ref"]: r for r in t["contacts.csv"]}
    assert c["c-kunde"]["cvr"] == "12345678" and c["c-kunde"]["payment_terms_days"] == "30" and c["c-kunde"]["is_customer"] == "true"
    assert "c-lev" not in c, "leverandør uden kontaktdata må ikke opfindes"
    assert {r["system_account_type"] for r in t["accounts.csv"]} >= {"debtors", "creditors", "retained_earnings"}
    assert len(t["trial_balance.csv"]) == 11, "sumkonto 999 skal ikke med"
    rep = open(os.path.join(base, "build_report.txt")).read()
    assert "uden kobling til faktura/køb: 1" in rep and "Afvigelser mod Dineros saldobalance: 0" in rep, rep
    print("OK")

# MCP-formen: camelCase og ingen bilagstype -> faktura genkendes på nummer + dato
with tempfile.TemporaryDirectory() as base:
    exp = os.path.join(base, "export"); os.makedirs(exp)
    write(exp, "years.json", [{"name": "2025", "fromDate": "2025-01-01", "toDate": "2025-12-31"}])
    rows = [(122, 1000, "2025-03-31", "konsulenttimer", -126000), (122, 64000, "2025-03-31", "konsulenttimer", -31500),
            (122, 53000, "2025-03-31", "konsulenttimer", 157500), (122, 7220, "2025-03-05", "#Gebyr", 735),
            (122, 63000, "2025-03-05", "#Gebyr", -735)]
    write(exp, "entries_2025.json", [{"voucherNumber": n, "accountNumber": a, "date": d, "text": t, "amount": x, "type": "Normal"}
                                     for n, a, d, t, x in rows])
    write(exp, "invoices.json", [{"number": 122, "date": "2025-03-31", "contactGuid": "c1", "contactName": "Kunde"}])
    write(exp, "saldo_2025.json", {"lines": []})
    open(os.path.join(base, "account_map.csv"), "w").write("source_account_number,target_account_number\n" +
                                                           "".join(f"{a},1\n" for a in (1000, 64000, 53000, 7220, 63000)))
    assert build(base, "2026-01-01") == 0
    z = zipfile.ZipFile(os.path.join(base, "migration.zip"))
    v = {r["voucher_ref"]: r for r in csv.DictReader(io.StringIO(z.read("vouchers.csv").decode()))}
    assert v["2025:Invoice:122"]["type"] == "sales_invoice" and v["2025:Bilag:122"]["type"] == "", v
    print("OK (MCP-form)")
