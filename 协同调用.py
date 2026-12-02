"""Invoke the same local workflow service used by the browser UI."""
import argparse
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description='从本机协同台运行模板并输出 JSON 回执')
    parser.add_argument('--port', type=int, default=8775)
    parser.add_argument('--list', action='store_true', help='显示可用模板')
    parser.add_argument('--roles', action='store_true', help='输出当前岗位配置，供其他实例复用')
    parser.add_argument('--key', default='', help='相同任务共用的去重标识')
    parser.add_argument('--template', default='decision')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--brief', help='任务说明')
    source.add_argument('--input', type=Path, help='读取 UTF-8 任务说明')
    parser.add_argument('--workspace', type=Path, help='指定已存在的具体项目文件夹')
    parser.add_argument('--live', action='store_true', help='消耗相应账号额度，实际执行')
    parser.add_argument('--receipt', help='查询已有任务编号，无需重新派单')
    args = parser.parse_args()
    base = f'http://127.0.0.1:{args.port}'

    def api(path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = Request(base + path, data=data, headers={'Origin':base, 'Content-Type':'application/json'})
        try:
            with urlopen(request, timeout=90) as response:
                return json.load(response)
        except HTTPError as exc:
            raise ValueError(json.load(exc).get('error', str(exc))) from exc

    if api('/healthz').get('app') != 'multi-model-hub':
        raise ValueError('端口上的服务与当前协同包不匹配。')
    if args.list:
        result = api('/api/workflows')
    elif args.roles:
        result = api('/api/state')['roles']
    elif args.receipt:
        import re
        if not re.fullmatch('[a-f0-9]{16}', args.receipt):
            raise ValueError('任务编号格式无效。')
        result = api('/api/runs/' + args.receipt)
    else:
        brief = args.input.read_text(encoding='utf-8-sig') if args.input else args.brief
        plan = api('/api/workflows/plan', dict(template=args.template, brief=brief))
        if args.workspace:
            plan['workspace'] = str(args.workspace.resolve())
        run = api('/api/runs', dict(**plan, mode='live' if args.live else 'preview', requestKey=args.key))
        print('任务编号 ' + run['id'], file=sys.stderr, flush=True)
        while True:
            result = api('/api/runs/' + run['id'])
            if result['status'] not in ('queued','running'):
                break
            time.sleep(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(isinstance(result, dict) and result.get('status') in ('failed','cancelled','skipped'))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (URLError, OSError, ValueError) as exc:
        sys.exit('调用失败，请检查本机协同台及配置。' + str(exc))
