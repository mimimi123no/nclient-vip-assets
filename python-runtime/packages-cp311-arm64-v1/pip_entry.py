"""Called as a real .py job by Lua; results are files, never success print strings."""
import json
import os
from pathlib import Path
import traceback
import ncl_pip

root = Path('/data/data/com.sandboxol.blockymods.channel.official/Media')
request = json.loads((root / 'python_pip_request.json').read_text(encoding='utf-8'))
try:
    result = ncl_pip.install(request)
except BaseException:
    result = {'ok': False, 'pid': os.getpid(), 'traceback': traceback.format_exc()}
result['request_id'] = request['request_id']
temporary = root / 'python_pip_report.json.tmp'
temporary.write_text(json.dumps(result, indent=2), encoding='utf-8')
temporary.replace(root / 'python_pip_report.json')
if not result['ok']:
    raise RuntimeError('pip job failed; see python_pip_report.json')
