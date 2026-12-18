'use strict';
// Offline importer for reviewed research files. No automatic trust promotion.
// Usage: node import_funder_candidates.cjs input.json output.json
const fs=require('node:fs');
const path=require('node:path');
const {normalize}=require('./mca_detection.cjs');
function importCandidates(catalog,input){
  const rows=Array.isArray(input)?input:input?.funders;
  if(!Array.isArray(rows)||rows.length>10000)throw Error('Expected a funders array of at most 10,000 records');
  const result=structuredClone(catalog), names=new Set(), ids=new Set();
  for(const entry of result.entries){ids.add(entry.id);for(const name of [entry.company,...entry.aliases,...entry.legacyAliases,...(entry.research?.candidateNames||[]),...(entry.research?.generatedAliases||[]),...(entry.research?.guideDescriptors||[]),entry.supplied?.officialName,entry.supplied?.legalName,...(entry.supplied?.identityAliases||[])])if(normalize(name))names.add(normalize(name));}
  const report={added:0,duplicate:0,rejected:0};
  for(const row of rows){
    const company=typeof row==='string'?row:row?.official_name;
    const sourceValues=typeof row==='object'&&row!==null?row.evidence_sources||row.verification_sources||[]:[];
    const sources=Array.isArray(sourceValues)?sourceValues.filter(s=>typeof s==='string'&&/^https?:\/\//i.test(s)).slice(0,20):[];
    const key=normalize(company);
    if(typeof company!=='string'||company.length>160||key.length<5||!/[a-z]/.test(key)||/[\r\n\t]/.test(company)||sources.some(s=>/virginia\.gov|scc\.virginia/i.test(s))){report.rejected++;continue;}
    if(names.has(key)){report.duplicate++;continue;}
    const id='research-import-'+key.replace(/ /g,'-');if(ids.has(id)){report.duplicate++;continue;}
    // No supplied aliases, IDs, direction, role or confidence are promoted by this names-only importer.
    result.entries.push({id,company:company.trim(),aliases:[],legacyAliases:[],identityStatus:'research-candidate',products:[],research:{evidence:[{role:'imported-name-candidate',sources}]}});
    names.add(key);ids.add(id);report.added++;
  }
  return {catalog:result,report};
}
if(require.main===module){
  const [input,output]=process.argv.slice(2);if(!input||!output)throw Error('Usage: node import_funder_candidates.cjs input.json output.json');
  const canonical=path.join(__dirname,'funder_directory.json');if(path.resolve(output)===canonical)throw Error('Write to a separate review file; replace canonical catalog only after validation');
  if(fs.statSync(input).size>16*1024*1024)throw Error('Input file exceeds 16 MiB');
  const result=importCandidates(require(canonical),JSON.parse(fs.readFileSync(input,'utf8')));
  fs.writeFileSync(output,JSON.stringify(result.catalog)+'\n',{flag:'wx'});console.log(JSON.stringify(result.report));
}
module.exports={importCandidates};
