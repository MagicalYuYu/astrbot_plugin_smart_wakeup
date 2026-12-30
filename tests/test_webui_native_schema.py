# Run within actual AstrBot image, mounting only a read-only candidate; no production data.
import copy
import json
from pathlib import Path
from modules.web_api import _extract_defaults_from_schema as defaults, _validate_config_against_schema as check
from astrbot.core.config.astrbot_config import AstrBotConfig
root = str(Path(__file__).resolve().parents[1])
schema = json.loads(Path(root, '_conf_schema.json').read_text())
config = defaults(root)
native = AstrBotConfig._config_schema_to_default_config(None, schema)
assert config == native, [k for k in config if config[k] != native.get(k)]
assert not check(root, config)
bad = copy.deepcopy(config)
text_keys = [key for key, field in schema['fetcher']['items'].items() if field['type'] == 'text']
for key in text_keys:
    bad = copy.deepcopy(config)
    bad['fetcher'][key] = 42
    assert check(root, bad), key
bad = copy.deepcopy(config)
bad['advanced']['splitter_advanced']['max_segments'] = False
assert check(root, bad)
fixture = copy.deepcopy(config)
fixture['advanced']['group_overrides'] = [{'__template_key':'group_override','group_id':'fixture','proactive_enabled':False,'proactive_probability':None}]
assert not check(root, fixture)
fixture['advanced']['group_overrides'][0]['proactive_enabled'] = 'false'
assert check(root, fixture)
print('Native/default equivalence and recursive type checks:',len(config),'categories',sum(map(len,config.values())),'fields;',len(text_keys),'text fields')
