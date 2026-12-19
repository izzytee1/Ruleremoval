import json, os
from pathlib import Path
from fastapi.testclient import TestClient
from forge_backend.main import app
root=Path(__file__).resolve().parents[1]
spec=app.openapi()
release=json.loads(Path(os.environ.get('AURORA_QUALIFICATION_OPENAPI', '/workspace/aurora-release/deliverables/openapi.json')).read_text())
methods={'get','post','put','patch','delete','head','options','trace'}
rows=[]
for path,item in spec['paths'].items():
 for method,op in item.items():
  if method in methods:
   rows.append({'method':method.upper(),'path':path,'operationId':op.get('operationId'),'responses':op.get('responses'), 'behavior_status':'Not individually certified by schema inspection; see route matrix and regression logs'})
result={'paths':len(spec['paths']),'operations':len(rows),'schemas':len(spec['components']['schemas']),'exact_release_spec_match':spec==release,'changed_sections':[k for k in set(spec)|set(release) if spec.get(k)!=release.get(k)],'operations_inventory':rows}
(root/'qualification/logs/api-contract.json').write_text(json.dumps(result,indent=2))
print({k:v for k,v in result.items() if k!='operations_inventory'})
with TestClient(app,base_url='https://testserver') as client:
 for path in ['/health','/ready']:
  r=client.get(path);print(path,r.status_code,r.json());assert r.status_code==200
