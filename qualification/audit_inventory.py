"""Read-only structural inventory; does not certify behavioral correctness."""
import ast, collections, hashlib, json, subprocess
from pathlib import Path
root = Path(__file__).resolve().parents[1]
out = root/'qualification/logs'
files = subprocess.check_output(['git','ls-files'],cwd=root,text=True).splitlines()
rows=[]; duplicates=[]; syntax=[]; clone_groups=collections.defaultdict(list)
for name in files:
    p=root/name
    if p.suffix not in {'.py','.js','.cjs','.cs','.sql','.ps1','.cmd','.yml'}: continue
    data=p.read_bytes(); rows.append({'file':name,'lines':len(data.splitlines()),'sha256':hashlib.sha256(data).hexdigest(),'review':'structural inventory; behavioral evidence in JUnit/coverage'})
    if p.suffix=='.py':
        try: tree=ast.parse(data,filename=name)
        except SyntaxError as e: syntax.append(str(e)); continue
        names=collections.Counter(n.name for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)))
        duplicates.extend([{'file':name,'name':n,'count':c} for n,c in names.items() if c>1])
        if '/tests/' not in name:
            for n in ast.walk(tree):
                if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and len(n.body)>2:
                    key=ast.dump(ast.Module(body=n.body,type_ignores=[]),include_attributes=False)
                    clone_groups[key].append(f'{name}:{n.lineno}:{n.name}')
(out/'source-inventory.json').write_text(json.dumps({'files':rows,'syntax_errors':syntax,'duplicate_top_level':duplicates,'identical_function_bodies':[v for v in clone_groups.values() if len(v)>1]},indent=2))
print('Inventoried',len(rows),'files; syntax errors',len(syntax),'duplicate definitions',len(duplicates))
