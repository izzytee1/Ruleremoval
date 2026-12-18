import asyncio
from forge_backend.services.scanner_v44_engine import run_v44_engine, engine_rows_to_companies

def test_v44_backend_core_extracts_application():
    out=asyncio.run(run_v44_engine([{"source_id":"ABC/app.pdf","name":"app.pdf","mime_type":"application/pdf","text":"Business Name: ABC LLC\nDoing Business As: ABC Services\nOwner Name: John Smith\nMonthly Revenue: $100000\nBusiness Address: 123 Main St Miami FL 33101\nPhone: 305-555-1212\nEmail: john@example.com\nEIN: 12-3456789","meta":{"pages":1}}]))
    assert out["engine"]["version"]=="2026-09-30-v44"
    assert len(out["rows"])==1
    row=out["rows"][0]
    assert row["Company"]=="ABC LLC"
    assert row["DBA"]=="ABC Services"
    assert row["_revenueValue"]==100000
    companies=engine_rows_to_companies(out["rows"])
    assert companies[0]["staged_data"]["revenue_amount"]==100000
    assert companies[0]["dba"]=="ABC Services"
    assert companies[0]["contacts"][0]["name"]=="John Smith"


def test_statement_deposits_fill_only_missing_application_revenue():
    statement = (
        "Chase Business Checking\nStatement Period: 01/01/2026 to 01/31/2026\n"
        "CHECKING SUMMARY\nBeginning Balance $1,000.00\n"
        "Deposits and Additions $87,500.00\nElectronic Withdrawals $88,000.00\n"
        "Ending Balance ($500.00)\n*end*summary"
    )
    def documents(application):
        return [
            {"source_id": "Acme/app.pdf", "name": "app.pdf", "text": application},
            {"source_id": "Acme/jan-statement.pdf", "name": "jan-statement.pdf", "text": statement},
        ]
    no_revenue = asyncio.run(run_v44_engine(documents(
        "Business Name: Acme LLC\nOwner Name: John Smith\nRequested Funding: $300,000\n"
        "Business Address: 123 Main St Miami FL 33101")))["rows"][0]
    assert no_revenue["Revenue"] == "$100,000"
    assert no_revenue["Approval"] == "$250,000"
    assert no_revenue["_fieldSources"]["revenue"] == "statement average deposits"
    assert no_revenue["_statementDetails"][0]["ending"] == -500
    assert no_revenue["_statementDetails"][0]["deposits"] == 87500
    with_revenue = asyncio.run(run_v44_engine(documents(
        "Business Name: Acme LLC\nOwner Name: John Smith\nMonthly Revenue: $87,001\n"
        "Requested Funding: $300,000\nBusiness Address: 123 Main St Miami FL 33101")))["rows"][0]
    assert with_revenue["Revenue"] == "$100,000"
    assert with_revenue["_fieldSources"]["revenue"] == "application monthly revenue"


def test_two_owners_keep_their_own_phone_and_email():
    application = (
        "Business Name: Dual Owners LLC\n"
        "Owner Name: John Smith\nMobile: 305-555-1212\nEmail: john@example.com\n"
        "Owner Name: Jane Doe\nMobile: 305-555-3434\nEmail: jane@example.com\n"
        "Monthly Revenue: $100,000\nBusiness Address: 123 Main St Miami FL 33101"
    )
    output = asyncio.run(run_v44_engine([{"source_id": "Dual/app.pdf", "name": "app.pdf", "text": application}]))
    contacts = engine_rows_to_companies(output["rows"])[0]["contacts"]
    by_name = {contact["name"]: contact for contact in contacts}
    assert [phone["value"] for phone in by_name["John Smith"]["phones"]] == ["(305) 555-1212"]
    assert [email["value"] for email in by_name["John Smith"]["emails"]] == ["john@example.com"]
    assert [phone["value"] for phone in by_name["Jane Doe"]["phones"]] == ["(305) 555-3434"]
    assert [email["value"] for email in by_name["Jane Doe"]["emails"]] == ["jane@example.com"]


def test_application_revenue_accepts_double_dollar_form_and_large_rounding():
    docs = [
        {"source_id":"Foods/Foods USE_THIS_APP.pdf","name":"Foods USE_THIS_APP.pdf","text":"Business Name: Foods And Finds\nOwner Name: Irfan Mir\nAverage Monthly Revenue:$ $162,100 Monthly Credit Card Processing:$\nBusiness Address: 109 Wolfer Industrial Park Spring Valley IL 61362"},
        {"source_id":"Metal/Metal USE_THIS_APP.pdf","name":"Metal USE_THIS_APP.pdf","text":"Business Name: G&S Metal Products INC\nOwner Name: Mark Schwartz\nAverage Monthly Revenue:$ $1,680,329 Monthly Credit Card Processing:$\nBusiness Address: 3330 E 79th St Cleveland OH 44127"},
    ]
    out = asyncio.run(run_v44_engine(docs))["rows"]
    by_company = {r["Company"]: r for r in out}
    assert by_company["Foods And Finds"]["Revenue"] == "$200,000"
    assert by_company["Foods And Finds"]["Approval"] == "$350,000"
    assert by_company["G&S Metal Products INC"]["Revenue"] == "$1,700,000"
    assert by_company["G&S Metal Products INC"]["Approval"] == "$1,850,000"
    assert all(r["_fieldSources"]["revenue"] == "application monthly revenue" for r in out)


def test_repeated_two_column_owner_labels_do_not_become_owner_name_suffixes():
    application = (
        "Business Name: Example LLC\nBusiness Owner Information(1) Business Owner Information(2)\n"
        "Full Name: Joseph Vasquez Full Name:\nPhones:\n8457434911\n"
        "E-mails:\njoseph@example.com\nAUTHORIZATIONS\nName Printed: Joseph Vasquez Name Printed:\n"
        "Average Monthly Revenue:$ $7,865\nBusiness Address: 99 Hawkins Dr Montgomery NY 12549"
    )
    out = asyncio.run(run_v44_engine([{"source_id":"Example/USE_THIS_APP.pdf","name":"USE_THIS_APP.pdf","text":application}]))
    company = engine_rows_to_companies(out["rows"])[0]
    assert company["staged_data"]["owner"] == "Joseph Vasquez"
    assert [e["value"] for e in company["contacts"][0]["emails"]] == ["joseph@example.com"]


def test_statement_summary_repairs_wells_activity_date_and_account_continuity():
    wells = (
        "Wells Fargo Bank, N.A.\nAccount summary\nOptimize Business Checking\n"
        "Account number Beginning balance Total credits Total debits Ending balance\n"
        "9774653993 $43,585.61 $467,412.77 -$508,005.52 $2,992.86\n"
    )
    activity_mar = (
        "Account\nXXXXXX0194\nDate\nMarch 31, 2026\nActivity summary\n"
        "Opening balance on 2 March 2026 $120,291.17\nDeposits and other credits 11 $376,598.78\n"
        "Debits 53 $428,691.91\nClosing balance on 31 March 2026 $68,198.04\n"
    )
    activity_febsame = (
        "Account\nXXXXXX0194\nDate\nFebruary 27, 2026\nActivity summary\n"
        "Opening balance on 2 February 2026 $541.69\nDeposits and other credits 2 $160,929.64\n"
        "Debits 5 $41,180.16\nClosing balance on 1 March 2026 $120,291.17\n"
    )
    other_feb = (
        "ACCOUNT NUMBER XXXXXX9141\nSTATEMENT PERIOD 1/30/26 - 2/27/26\n"
        "Beginning Balance 44,083.58\n4 Deposits 61,641.35\n2 Other Credits 268,359.00\n"
        "9 Withdrawals 70,542.88\n45 Other Debits 300,526.52\nEnding Balance 3,014.53\n"
    )
    app = "Business Name: Repair Test LLC\nOwner Name: Jane Doe\nMonthly Revenue: $100,000\n"
    out = asyncio.run(run_v44_engine([
        {"source_id":"Repair/app.pdf","name":"app.pdf","text":app},
        {"source_id":"Repair/Statement03312026.pdf","name":"Statement03312026.pdf","text":activity_mar},
        {"source_id":"Repair/Statement02272026.pdf","name":"Statement02272026.pdf","text":activity_febsame},
        {"source_id":"Repair/other-feb.pdf","name":"other-feb.pdf","text":other_feb},
    ]))["rows"][0]
    # Latest account 0194 must stay on account 0194 in February rather than switching to 9141 for higher deposits.
    details = out["_statementDetails"]
    assert details[0]["label"] == "MAR" and details[0]["deposits"] == 376598.78 and details[0]["ending"] == 68198.04
    assert details[1]["label"] == "FEB" and details[1]["account"] == "XXXX0194"
    assert details[1]["deposits"] == 160929.64 and details[1]["ending"] == 120291.17


def test_wells_account_number_does_not_shift_financial_columns():
    docs=[
        {"source_id":"E/app.pdf","name":"app.pdf","text":"Business Name: Emanuel Motors LLC\nOwner Name: Jane Doe\nMonthly Revenue: $100,000"},
        {"source_id":"E/mar.pdf","name":"mar.pdf","text":"Wells Fargo Bank, N.A.\nAccount summary\nOptimize Business Checking\nAccount number Beginning balance Total credits Total debits Ending balance\n9774653993 $43,585.61 $467,412.77 -$508,005.52 $2,992.86"},
    ]
    row=asyncio.run(run_v44_engine(docs))["rows"][0]
    detail=row["_statementDetails"][0]
    assert detail["deposits"] == 467412.77
    assert detail["ending"] == 2992.86


def test_statement_and_mtd_values_keep_cents_and_signed_balance():
    app = "Business Name: Acme LLC\nOwner Name: John Smith\nMonthly Revenue: $87,001\nBusiness Address: 123 Main St Miami FL 33101"
    jan = "Chase Business Checking\nStatement Period: 01/01/2026 to 01/31/2026\nCHECKING SUMMARY\nBeginning Balance $1,000.00\nDeposits and Additions $87,500.25\nElectronic Withdrawals $88,000.50\nEnding Balance ($500.25)\n*end*summary"
    mtd = "Chase Business Checking\nStatement Period: 02/01/2026 to 02/14/2026\nCHECKING SUMMARY\nBeginning Balance $1,000.00\nDeposits and Additions $10,000.01\nElectronic Withdrawals $1,000.00\nEnding Balance $10,000.01\n*end*summary"
    rows = asyncio.run(run_v44_engine([
        {"source_id": "Acme/app.pdf", "name": "app.pdf", "text": app},
        {"source_id": "Acme/jan-statement.pdf", "name": "jan-statement.pdf", "text": jan},
        {"source_id": "Acme/mtd.pdf", "name": "mtd.pdf", "text": mtd},
    ]))["rows"]
    completed, partial = rows[0]["_statementDetails"]
    assert completed["deposits"] == 87500.25 and completed["ending"] == -500.25
    assert partial["label"] == "MTD" and partial["date"] == "2026-02-14"
    assert partial["deposits"] == 10000.01 and partial["ending"] == 10000.01
    assert engine_rows_to_companies(rows)[0]["statements"] == rows[0]["_statementDetails"]
