// Run: node tests/test_webui_schema.cjs [schema-path]
const assert=require('node:assert/strict');
const fs=require('node:fs');
const schema=JSON.parse(fs.readFileSync(process.argv[2]||'_conf_schema.json','utf8'));
const model=require('../pages/config/schema-model.js');
const all=model.normalizeConfig(schema,{});
let count=0;
for(const [category, def] of Object.entries(schema)) {
  for(const [key,item] of Object.entries(def.items||{})){
    count++; assert.ok(Object.hasOwn(all[category],key), category+'.'+key);
    assert.deepEqual(all[category][key],model.defaults(item));
    if(item.type==='text') assert.equal(typeof all[category][key], 'string');
    if(item.type==='template_list') {
      const t=Object.keys(item.templates)[0], row=model.makeTemplate(item,t);
      assert.equal(row.__template_key,t);
      for(const [k,v] of Object.entries(item.templates[t].items)) assert.deepEqual(row[k],model.defaults(v));
      all[category][key].push(row);
    }
  }
}
all.advanced.group_overrides[0].proactive_enabled=false;
all.advanced.group_overrides[0].group_id='fixture-group';
all.advanced.group_overrides[0].energy_decay_rate=0.25;
all.advanced.group_overrides[0]._uid=1;
const clean=model.clean(all);
assert.equal(clean.advanced.group_overrides[0].proactive_enabled,false);
assert.equal(clean.advanced.group_overrides[0].proactive_probability,null);
assert.equal(clean.advanced.group_overrides[0]._uid,undefined);
assert.ok(model.equal(clean,model.normalizeConfig(schema,clean)));
assert.equal(model.normalizeConfig(schema,{advanced:{splitter_advanced:null}}).advanced.splitter_advanced.max_segments,7);
assert.equal(model.normalize({type:'float',default:null},''),null);
assert.equal(model.normalize({type:'int',default:null},''),null);
assert.equal(model.normalize({type:'string',default:null},''),'');
assert.throws(()=>model.normalizeConfig(schema,{advanced:[]}));
assert.ok(!model.equal(clean,{...clean,advanced:{}}));
console.log('schema model coverage:',Object.keys(schema).length,'categories,',count,'top-level fields; nested template and defaults, null/false, malformed inputs, readback passed');
