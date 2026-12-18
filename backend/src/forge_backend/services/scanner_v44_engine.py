from __future__ import annotations
import asyncio, json
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[3] / "scanner_engine"
RUNNER = ENGINE_DIR / "v44_runner.cjs"

class ScannerEngineError(RuntimeError): pass

async def _run_v44_batch(documents: list[dict], learning_rules: list[dict] | None = None) -> dict:
    try:
        proc = await asyncio.create_subprocess_exec("node", str(RUNNER), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError as exc:
        raise ScannerEngineError("Node.js is required for the extracted Scanner-v44 engine") from exc
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(json.dumps({"documents": documents, "learning_rules": learning_rules or []}, separators=(",", ":")).encode()),
            timeout=300,
        )
    except TimeoutError as exc:
        proc.kill()
        await proc.communicate()
        raise ScannerEngineError("Scanner-v44 engine timed out") from exc
    if proc.returncode != 0:
        detail = stderr.decode(errors="replace").strip()[-2000:]
        raise ScannerEngineError("Scanner-v44 engine failed" + (f": {detail}" if detail else ""))
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ScannerEngineError("Scanner-v44 returned invalid JSON") from exc


async def run_v44_engine(documents: list[dict], learning_rules: list[dict] | None = None) -> dict:
    if not RUNNER.is_file():
        raise ScannerEngineError("Scanner-v44 backend runner is missing")
    if not documents:
        return await _run_v44_batch([], learning_rules)

    # Process one source folder/company at a time. This keeps large ZIPs bounded
    # without imposing a document-count limit and preserves each company's full
    # application/statement context inside the v44 engine.
    groups: dict[str, list[dict]] = {}
    for document in documents:
        source = str(document.get("source_id") or document.get("name") or "")
        parent = source.rsplit("/", 1)[0] if "/" in source else "__root__"
        groups.setdefault(parent, []).append(document)

    if len(groups) == 1:
        return await _run_v44_batch(documents, learning_rules)

    # Pack complete company folders into moderate batches to avoid both one huge
    # Node process and hundreds of tiny process launches. Never split a folder.
    batches: list[list[dict]] = []
    current: list[dict] = []
    for group_documents in groups.values():
        if current and len(current) + len(group_documents) > 60:
            batches.append(current)
            current = []
        current.extend(group_documents)
    if current:
        batches.append(current)

    merged = {"engine": None, "rows": [], "auditRows": [], "blankCount": 0, "files": []}
    for batch_documents in batches:
        result = await _run_v44_batch(batch_documents, learning_rules)
        if merged["engine"] is None:
            merged["engine"] = result.get("engine")
        merged["rows"].extend(result.get("rows") or [])
        merged["auditRows"].extend(result.get("auditRows") or [])
        merged["blankCount"] += int(result.get("blankCount") or 0)
        merged["files"].extend(result.get("files") or [])
    return merged

def _money(value):
    if value is None or value == "": return None
    if isinstance(value, (int,float)): return float(value)
    raw=str(value).replace("$","").replace(",","").strip()
    try: return float(raw)
    except ValueError: return None

def engine_rows_to_companies(rows: list[dict]) -> list[dict]:
    companies=[]
    for row in rows:
        details=row.get("_statementDetails") or []
        dated=sorted([x for x in details if x and x.get("date")],key=lambda x:str(x.get("date")),reverse=True)
        complete=[x for x in dated if x.get("deposits") is not None and x.get("ending") is not None]
        latest=(complete or dated or details or [{}])[0]
        contacts=[]
        mobile=set(row.get("_mobilePhones") or []); landline=set(row.get("_landlinePhones") or [])
        for c in row.get("_ownerContacts") or []:
            phones=[]
            for p in c.get("phones") or []: phones.append({"value":str(p),"type":"mobile" if p in mobile else "landline" if p in landline else ""})
            contacts.append({"name":str(c.get("name") or ""),"phones":phones,"emails":[{"value":str(e)} for e in c.get("emails") or []]})
        if not contacts: contacts=[{"name":str(n),"phones":[],"emails":[]} for n in row.get("_owners") or []]
        company=str(row.get("Company") or "").strip(); key=str(row.get("_folder") or company).strip()
        notes=str(row.get("_notes") or "")
        application_source=str(row.get("_applicationSource") or "")
        statement_source=str(row.get("_statementSource") or "")
        revenue_value=row.get("_revenueValue")
        if revenue_value is None: revenue_value=row.get("Revenue")
        staged={
            "company":company,"owner":str(row.get("Owner") or ""),"address":str(row.get("Address") or ""),"app_date":str(row.get("App Date") or ""),
            "dob":str(row.get("DOB") or ""),"ssn":str(row.get("SSN") or ""),"ein":str(row.get("EIN") or ""),"start_date":str(row.get("Start Date") or ""),
            "bank_name":str(latest.get("bank") or ""),"account_number":str(row.get("_rawAccountNumber") or ""),"routing_number":str(row.get("_routingNumber") or ""),"revenue_amount":_money(revenue_value),
            "revenue_source":str((row.get("_fieldSources") or {}).get("revenue") or ""),"monthly_deposits_amount":_money(latest.get("deposits")),"ending_balance_amount":_money(latest.get("ending")),
            "mca":row.get("_mcaDetails") if isinstance(row.get("_mcaDetails"), list) else ([{"summary":row.get("_mca")}] if row.get("_mca") else []),"notes":notes}
        sources=row.get("_fieldSources") or {}
        fields=[]
        for name,value,source_type,source_id in (
            ("company",company,sources.get("company"),application_source),
            ("dba",str(row.get("DBA") or ""),sources.get("dba"),application_source),
            ("owner",staged["owner"],sources.get("owner"),application_source),
            ("address",staged["address"],sources.get("address"),application_source),
            ("app_date",staged["app_date"],sources.get("appDate"),application_source),
            ("dob",staged["dob"],"application",application_source),
            ("ssn",staged["ssn"],"application",application_source),
            ("ein",staged["ein"],"application",application_source),
            ("start_date",staged["start_date"],sources.get("start"),application_source),
            ("revenue",staged["revenue_amount"],sources.get("revenue"),application_source if str(sources.get("revenue") or "").startswith("application") else statement_source),
            ("bank_name",staged["bank_name"],"bank statement",statement_source),
            ("account_number",staged["account_number"],"bank statement",statement_source),
            ("routing_number",staged["routing_number"],"bank statement",str(row.get("_routingSource") or statement_source)),
            ("monthly_deposits",staged["monthly_deposits_amount"],"bank statement",statement_source),
            ("ending_balance",staged["ending_balance_amount"],"bank statement",statement_source),
        ):
            found=value is not None and value!=""
            fields.append({"field_name":name,"value_text":str(value) if found else "",
                           "value_number":float(value) if isinstance(value,(int,float)) and found else None,
                           "source_type":str(source_type or ""),"source_id":source_id or None,
                           "extraction_method":"native_pdf","confidence":None,
                           "state":"found" if found else "absent","selected":found})
        reasons=list(row.get("_reviewReasons") or [])
        companies.append({"company_key":key,"company_name":company,"dba":str(row.get("DBA") or ""),"staged_data":staged,
            "contacts":contacts,"statements":details,"fields":fields,
            "score":max(0,min(100,int(row.get("Score") or row.get("score") or 0))),
            "needs_review":bool(reasons),"review_reasons":reasons})
    return companies
