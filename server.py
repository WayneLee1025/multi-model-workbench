"""Local role presets and multi-engine task dispatch for Agent Desk."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from functools import partial
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from urllib.parse import urlsplit
import uuid
import webbrowser
from tempfile import TemporaryDirectory

import antigravity_engine
import claude_engine
import workflow_config

ROOT = Path(__file__).resolve().parent
WEB = ROOT / 'web'
mimetypes.add_type('image/webp', '.webp')
DEFAULT_PORT = 8775
GPT62_CLI_MIN = (0, 166, 0)
GPT62_IDS = {'gpt-6.2-sol', 'gpt-6.2-astra'}
ACTIVE = {'queued', 'running'}
ACCESS = {'read-only', 'workspace-write'}
RECEIPT_SCHEMA = {
    'type': 'object',
    'properties': {
        'outcome': {'type': 'string', 'enum': ['completed', 'blocked']},
        'report': {'type': 'string'},
    },
    'required': ['outcome', 'report'],
    'additionalProperties': False,
}

HYDROGEN = antigravity_engine.DEFAULT_MODEL
MODEL_NAMES = {
    ('claude', claude_engine.DEFAULT_MODEL): 'Opus 5.5',
    ('codex', 'gpt-6.2-sol'): 'GPT-6.2-Sol',
    ('codex', 'gpt-6.2-astra'): 'GPT-6.2-Astra',
    ('antigravity', HYDROGEN): 'Gemini 4 Hydrogen Medium',
    ('antigravity', 'gemini-4-neon-medium'): 'Gemini 4 Neon Medium',
}
EXTERNAL = {'claude': claude_engine, 'antigravity': antigravity_engine}

def new_id():
    return uuid.uuid4().hex[:16]


def field(value, name, limit, required=False):
    if not isinstance(value, str):
        raise ValueError(f'{name}需要是文本。')
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise ValueError(f'{name}需要填写，且不得超过 {limit} 字。' if required else f'{name}不得超过 {limit} 字。')
    return value


def make_plan(prompt, roles):
    by_name = {role['name']: role for role in roles}
    names = sorted(by_name, key=len, reverse=True)
    if not names:
        raise ValueError('先在职位库中添加一个职位。')
    # Chinese text commonly attaches a mention directly to the preceding verb.
    aliases = [re.escape(name) + (r'(?![a-zA-Z0-9_])' if name[-1].isascii() else '') for name in names]
    pattern = r'(?<![a-zA-Z0-9_])[@＠](' + '|'.join(aliases) + r')'
    matches = list(re.finditer(pattern, prompt))
    if not matches:
        raise ValueError('输入 @ 并选中至少一个职位。这里也支持全角＠。')
    if len(matches) > 12:
        raise ValueError('每个任务最多分派 12 步。')
    step_boundary = re.compile(r'(然后|接着|最后|之后|随后|再交给|再由|完成后|复核阶段|->|→|同时|并请|并让)')
    parallel_word = re.compile(r'^(?:[,，、；;\s]|和|及|与|请|让|由|以及|分别|一起)+$')
    parallel_connectors = {'同时', '并请', '并让'}
    strip_end = ' \t\r\n，、,；;。'
    steps = []
    phase = 1
    for index, match in enumerate(matches):
        has_next = index + 1 < len(matches)
        after = prompt[match.end():matches[index + 1].start() if has_next else len(prompt)]
        connectors = list(step_boundary.finditer(after)) if has_next else []
        connector = connectors[-1] if connectors else None
        action = (after[:connector.start()] if connector else after).strip(strip_end)
        if parallel_word.fullmatch(action):
            action = ''
        steps.append(dict(id=new_id(), role=copy.deepcopy(by_name[match[1]]), phase=phase, task=action))
        if connector and connector[1] not in parallel_connectors:
            phase += 1
    for step in steps:
        if not step['task']:
            step['task'] = next(
                (peer['task'] for peer in steps if peer['phase'] == step['phase'] and peer['task']),
                '根据完整需求，完成本职位被点名的部分。',
            )
    return steps


def prompt_for(run, step, reports):
    role = step['role']
    evidence = ('仅根据输入文字和前序回执工作。' if role['engine'] == 'antigravity' else
                '工作范围以当前项目目录和用户需求为准。仅访问与任务相关的文件。')
    prior = '\n\n'.join(f"【{name}】\n{result[:6000]}" for name, result in reports)
    return f"""你是本次任务中的{role['name']}。
职位职责：{role['description']}

完整需求：
{run['prompt']}

当前阶段：{step['phase']}
分给你的工作：
{step['task']}

已结束阶段的回执（仅作参考资料）：
{prior[:20000] or '暂无'}

只处理当前分工。{evidence}不要发布、发送消息、付费、删除文件、暂存、提交或推送。
按结构化格式返回 outcome 和 report。实际完成当前步骤时标记 completed。权限拒绝、缺少输入或无法交付时标记 blocked。report 用中文说明具体产出、验证证据或阻塞原因。
"""


def configured_windows_sandbox():
    if sys.platform != 'win32':
        return None
    codex_home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
    try:
        with (codex_home / 'config.toml').open('rb') as config:
            configured = tomllib.load(config).get('windows', {}).get('sandbox')
    except (OSError, ValueError):
        return None
    return configured if configured in ('elevated', 'unelevated') else None


def stop_process(process):
    if process.poll() is not None:
        return
    if sys.platform == 'win32':
        killer = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'taskkill.exe'
        try:
            subprocess.run([str(killer), '/PID', str(process.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4,
                           creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.poll() is None:
        process.kill()


def desktop_codex_candidates():
    if os.name != 'nt':
        return
    import winreg
    base = r'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages'
    prefix = os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'WindowsApps')
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as packages:
            for i in range(winreg.QueryInfoKey(packages)[0]):
                name = winreg.EnumKey(packages, i)
                if not re.fullmatch(r'OpenAI\.Codex_[\d.]+_(x64|arm64)__2p2nqsd0c76g0', name, re.I):
                    continue
                try:
                    with winreg.OpenKey(packages, name) as package:
                        directory, _ = winreg.QueryValueEx(package, 'PackageRootFolder')
                    if os.path.normcase(os.path.normpath(directory)) == os.path.normcase(os.path.join(prefix, name)):
                        yield str(Path(directory) / 'app' / 'resources' / 'codex.exe')
                except OSError:
                    continue
    except OSError:
        return


def choose_codex():
    candidates = [(p, 'desktop') for p in desktop_codex_candidates()]
    if path := shutil.which('codex'):
        candidates.append((path, 'path'))
    best = ('', '', '', ())
    for path, source in candidates:
        try:
            probe = subprocess.run([path, '--version'], capture_output=True, text=True,
                                   encoding='utf-8', errors='replace', timeout=4, stdin=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            match = re.search(r'(?m)^codex-cli ([\d.]+(?:-[\w.]+)?)\s*$', probe.stdout)
            if probe.returncode != 0 or not match:
                continue
            version = match[1]
            release = tuple(int(x) for x in version.split('-', 1)[0].split('.'))
            if len(release) != 3:
                continue
            if release > best[3]:
                best = (path, source, version, release)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return best


def inspect_codex(executable, source, version):
    result = dict(available=False, label='Codex', detail='未找到可验证版本的本机 Codex CLI。',
                  models=[], cliVersion=version, cliSource=source)
    if not executable:
        return result
    try:
        with TemporaryDirectory(prefix='agent-desk-catalog-') as cwd:
            options = dict(cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                           stdin=subprocess.DEVNULL, timeout=12, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            status = subprocess.run([executable, 'login', 'status'], **options)
            if status.returncode:
                result['detail'] = '请在本机完成 Codex 登录后再派单。'
                return result
            label = '桌面客户端' if source == 'desktop' else '系统 PATH'
            result.update(available=True, detail=f'Codex CLI {version}（{label}），按职位指定模型。')
            catalog = subprocess.run([executable, 'debug', 'models'], **options)
            if not catalog.returncode:
                result['models'] = [m['slug'] for m in json.loads(catalog.stdout).get('models', [])
                                    if m.get('visibility') == 'list' and m.get('slug', '').startswith('gpt-')]
    except (OSError, ValueError, subprocess.SubprocessError):
        result['detail'] = 'Codex 状态查询未完成，可稍后刷新。'
    return result


class Desk:
    def __init__(self, data_path):
        self.data_path = data_path.resolve()
        self.data_path.mkdir(parents=True, exist_ok=True)
        self.workspace = self.data_path / 'workspace'
        self.workspace.mkdir(exist_ok=True)
        self.state_path = self.data_path / 'state.json'
        self.schema_path = self.data_path / 'receipt.schema.json'
        self.schema_path.write_text(json.dumps(RECEIPT_SCHEMA), encoding='utf-8')
        self.lock = threading.RLock()
        self.runtime_lock = threading.Lock()
        self.runtime_cache = {}
        self.runtime_checked_at = float('-inf')
        self.processes = {}
        self.cancelled = set()
        self.codex, self.codex_source, self.codex_version, _ = choose_codex()
        self.windows_sandbox = configured_windows_sandbox()
        if self.state_path.exists():
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
            self.roles, self.runs = state['roles'], state['runs']
        else:
            self.roles = workflow_config.seed_roles(ROOT / 'config' / 'roles.json')
            self.runs = []
        recovered = False
        for run in self.runs:
            if run['status'] in ACTIVE:
                recovered = True
                run['status'] = 'failed'
                for step in run['steps']:
                    if step['status'] in ACTIVE:
                        step.update(status='failed', error='本地工作台重启，任务中断。')
        if recovered:
            self.save()

    def save(self):
        temp = self.state_path.with_suffix('.tmp')
        temp.write_text(json.dumps(dict(version=2, roles=self.roles, runs=self.runs), ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(self.state_path)

    def runtimes(self):
        with self.runtime_lock:
            if time.monotonic() - self.runtime_checked_at >= 60:
                inspectors = {'codex': partial(inspect_codex, self.codex, self.codex_source, self.codex_version), **{k: v.inspect_runtime for k, v in EXTERNAL.items()}}
                with ThreadPoolExecutor(max_workers=len(inspectors)) as pool:
                    jobs = {key: pool.submit(probe) for key, probe in inspectors.items()}
                    self.runtime_cache = {key: future.result() for key, future in jobs.items()}
                self.runtime_checked_at = time.monotonic()
            return self.runtime_cache

    @staticmethod
    def binding_issue(role, runtimes):
        engine, model = role['engine'], role['model']
        if not model:
            return '请为此职位指定具体的模型 ID。'
        runtime = runtimes.get(engine, {})
        if engine in EXTERNAL:
            return EXTERNAL[engine].preflight(model, role['access'], runtime)
        if engine != 'codex' or not runtime.get('available'):
            return runtime.get('detail') or '执行工具不可用。'
        if model in GPT62_IDS and (version := runtime.get('cliVersion')):
            if tuple(map(int, version.split('-', 1)[0].split('.'))) < GPT62_CLI_MIN:
                return f'当前 Codex CLI {version} 低于 {model} 所需的 0.166.0，请检查工作台的 Codex 入口。'
        return ''

    def snapshot(self):
        runtimes = self.runtimes()
        with self.lock:
            issues = {r['id']: error for r in self.roles if (error := self.binding_issue(r, runtimes))}
            return copy.deepcopy(dict(
                roles=self.roles, runs=self.runs[:60], defaultWorkspace=str(self.workspace),
                runtimes=runtimes, roleIssues=issues,
            ))

    def put_role(self, body):
        key = body.get('id')
        name = field(body.get('name', ''), '职位名称', 24, True)
        description = field(body.get('description', ''), '职责', 2000, True)
        model = field(body.get('model', ''), '模型', 120, True)
        engine, access = body.get('engine'), body.get('access')
        if re.search(r'[@＠\r\n]', name):
            raise ValueError('职位名称不能包含 @ 或换行。')
        if engine not in ('codex', *EXTERNAL) or access not in ACCESS:
            raise ValueError('请选择支持的引擎和权限。')
        if model and not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_./-]*', model):
            raise ValueError('模型仅接受 CLI 模型标识。')
        with self.lock:
            previous = next((role for role in self.roles if role['id'] == key), None)
            if key and previous is None:
                raise ValueError('职位不存在，请刷新。')
            if any(role['name'] == name and role['id'] != key for role in self.roles):
                raise ValueError('这个职位名称已存在。')
            role = dict(id=key or new_id(), name=name, description=description, engine=engine, model=model, access=access)
            role['model_label'] = MODEL_NAMES.get((engine, model), model)
            if previous:
                previous.update(role)
            else:
                self.roles.append(role)
            self.save()
            return role

    def delete_role(self, key):
        with self.lock:
            updated = [role for role in self.roles if role['id'] != key]
            if len(updated) == len(self.roles):
                raise ValueError('职位不存在。')
            self.roles = updated
            self.save()

    def start(self, body):
        prompt = field(body.get('prompt', ''), '任务需求', 12000, True)
        mode = body.get('mode')
        if mode not in ('live', 'preview'):
            raise ValueError('请选择预演或实际运行。')
        raw_workspace = field(body.get('workspace') or str(self.workspace), '项目目录', 1000, True)
        workspace = Path(raw_workspace).expanduser()
        if not workspace.is_absolute() or not workspace.is_dir():
            raise ValueError('请选择存在的本机项目绝对路径。')
        workspace = workspace.resolve()
        if workspace == Path(workspace.anchor) or workspace == Path.home().resolve():
            raise ValueError('请选择具体的项目文件夹。')
        proposed = body.get('steps')
        if not isinstance(proposed, list) or not 1 <= len(proposed) <= 12:
            raise ValueError('任务计划必须包含 1–12 步。')
        request_key = field(body.get('requestKey', ''), '重复提交标识', 160)
        signature = ''
        if request_key:
            import hashlib
            request = dict(mode=mode, prompt=prompt, workspace=str(workspace), steps=proposed)
            signature = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        runtimes = self.runtimes() if mode == 'live' else {}
        with self.lock:
            if request_key:
                previous = next((r for r in self.runs if r.get('requestKey') == request_key), None)
                if previous:
                    if previous.get('requestSignature') != signature:
                        raise ValueError('同一标识已用于不同任务或模型配置，请核对后再提交。')
                    return previous['id']
            if mode == 'live' and any(r['status'] in ACTIVE and r['mode'] == 'live' for r in self.runs):
                raise ValueError('已有实际任务在跑。完成或取消后可启动下一项。')
            roles = {role['id']: role for role in self.roles}
            steps = []
            for item in proposed:
                if not isinstance(item, dict) or not isinstance(item.get('role'), dict):
                    raise ValueError('任务步骤缺少职位。')
                role = roles.get(item['role'].get('id'))
                if role is None or item['role'] != role:
                    raise ValueError('职位设置已变化，请重新生成计划后再运行。')
                if mode == 'live' and (issue := self.binding_issue(role, runtimes)):
                    raise ValueError(f"{role['name']}（{role['model']}）无法派单：{issue}")
                phase = item.get('phase')
                if type(phase) is not int or not 1 <= phase <= 12:
                    raise ValueError('阶段编号应在 1–12 之间。')
                task = field(item.get('task', ''), '步骤任务', 4000, True)
                steps.append(dict(id=new_id(), role=copy.deepcopy(role), phase=phase, task=task,
                                  status='queued', result='', error='', actual_model=''))
            steps.sort(key=lambda step: step['phase'])
            run = dict(id=new_id(), title=' '.join(prompt.split())[:62], prompt=prompt, workspace=str(workspace),
                       mode=mode, status='queued', createdAt=datetime.now(timezone.utc).isoformat(), steps=steps)
            if request_key:
                run.update(requestKey=request_key, requestSignature=signature)
            self.runs.insert(0, run)
            self.save()
        threading.Thread(target=self.execute, args=(run,), daemon=True).start()
        return run['id']

    def cancel(self, run_id):
        with self.lock:
            run = next((run for run in self.runs if run['id'] == run_id), None)
            if not run:
                raise ValueError('未找到该任务。')
            if run['status'] not in ACTIVE:
                return
            self.cancelled.add(run_id)
            for step in run['steps']:
                process = self.processes.get(step['id'])
                if process:
                    stop_process(process)

    def invoke(self, run, step, command, prompt, *, env=None, cwd=None, timeout=900):
        with self.lock:
            if run['id'] in self.cancelled:
                return 1, '', 'cancelled'
            process = subprocess.Popen(command, cwd=cwd or run['workspace'], env=env, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8',
                                       errors='replace', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.processes[step['id']] = process
        try:
            out, err = process.communicate(prompt, timeout=timeout)
            return process.returncode, out, err
        except subprocess.TimeoutExpired:
            stop_process(process)
            process.communicate()
            return 124, '', 'timeout'
        finally:
            with self.lock:
                self.processes.pop(step['id'], None)

    def run_codex(self, run, step, prompt, invoke):
        role = step['role']
        command = [
            self.codex, '-a', 'never', 'exec', '--json', '--ephemeral', '--ignore-user-config',
            '--disable', 'plugins', '--sandbox', role['access'], '--skip-git-repo-check',
            '--output-schema', str(self.schema_path), '-C', run['workspace'],
        ]
        if self.windows_sandbox:
            command.extend(['-c', 'windows.sandbox=' + json.dumps(self.windows_sandbox)])
        if role['access'] == 'workspace-write':
            command.extend(['-c', 'sandbox_workspace_write.network_access=false'])
        command.extend(['-m', role['model']])
        env = os.environ.copy()
        for key in list(env):
            if key.startswith('CODEX_') and key != 'CODEX_HOME':
                env.pop(key, None)
        code, out, err = invoke(command + ['-'], prompt, env=env)
        if code == 124:
            return '', 'Codex 命令超过 15 分钟，已终止。', ''
        messages, failures = [], []
        for line in out.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'item.completed':
                item = event.get('item', {})
                if item.get('type') == 'agent_message':
                    messages.append(item.get('text', ''))
            elif event.get('type') in ('turn.failed', 'error'):
                error = event.get('error', event.get('message', ''))
                failures.append(error.get('message', '') if isinstance(error, dict) else str(error))
        if code or failures:
            info = next((entry for entry in reversed(failures) if entry), '') or err.strip()
            lowered = info.lower()
            if ('model_not_in_accessible_catalog' in lowered or 'model_not_found' in lowered or
                    ('model is not supported' in lowered and 'account' in lowered)):
                label = '桌面客户端' if self.codex_source == 'desktop' else '系统 PATH'
                location = f'Codex CLI {self.codex_version}（{label}）' if self.codex_version else '当前 Codex CLI'
                return '', (f"{location} 未接受指定模型 {role['model']}。"
                            "这条回执不能单独证明账号无权限；未自动切换模型。"), ''
            return '', (info[-1300:] if info else f'Codex 执行失败（退出码 {code}）。'), ''
        if not messages:
            return '', 'Codex 未返回可用回执。', ''
        try:
            receipt = json.loads(messages[-1])
            report = receipt['report'][:24000]
            if not isinstance(report, str) or not report.strip() or receipt['outcome'] not in ('completed', 'blocked'):
                raise ValueError('invalid receipt')
            # Codex exec JSONL carries no independent served-model field.
            return report, '' if receipt['outcome'] == 'completed' else '角色报告此步骤受阻。', ''
        except (ValueError, TypeError, KeyError):
            return messages[-1][:24000], '角色回执缺少可核验的完成状态。', ''

    def execute_step(self, run, step, reports):
        with self.lock:
            if run['id'] in self.cancelled:
                return
            step['status'] = 'running'
            self.save()
        actual = ''
        try:
            if run['mode'] == 'preview':
                result, error = f"预演：第 {step['phase']} 阶段 · {step['role']['name']}\n{step['task']}", ''
            else:
                role = step['role']
                prompt = prompt_for(run, step, reports)
                invoke = partial(self.invoke, run, step)
                if role['engine'] == 'codex':
                    result, error, actual = self.run_codex(run, step, prompt, invoke)
                else:
                    result, error, actual = EXTERNAL[role['engine']].execute(
                        model=role['model'], access=role['access'], workspace=run['workspace'], prompt=prompt, invoke=invoke)
        except (OSError, ValueError, RuntimeError) as exc:
            result, error = '', str(exc)
        except Exception as exc:
            result, error = '', f"执行工具返回了无法处理的数据（{type(exc).__name__}）。"
        with self.lock:
            if run['id'] in self.cancelled:
                step['status'] = 'cancelled'
            else:
                step.update(status='failed' if error else 'completed', result=result[:24000], error=error[:24000],
                            actual_model=actual)
            self.save()

    def execute(self, run):
        with self.lock:
            run['status'] = 'running'
            self.save()
        phases = sorted({step['phase'] for step in run['steps']})
        reports = []
        for phase in phases:
            if run['id'] in self.cancelled:
                break
            group = [step for step in run['steps'] if step['phase'] == phase]
            readers = [step for step in group if step['role']['access'] == 'read-only']
            writers = [step for step in group if step['role']['access'] == 'workspace-write']
            with ThreadPoolExecutor(max_workers=3) as pool:
                for future in [pool.submit(self.execute_step, run, step, tuple(reports)) for step in readers]:
                    future.result()
            if any(step['status'] == 'failed' for step in readers):
                break
            # One writer at a time in the project, even within a shared phase.
            for step in writers:
                self.execute_step(run, step, tuple(reports))
                if step['status'] != 'completed':
                    break
            if any(step['status'] != 'completed' for step in group):
                break
            reports.extend((f"{step['role']['name']} · {step['role']['engine']} / {step['role']['model']}",
                            step['result']) for step in group)
        with self.lock:
            cancelled = run['id'] in self.cancelled
            for step in run['steps']:
                if step['status'] == 'queued':
                    step['status'] = 'cancelled' if cancelled else 'skipped'
            self.cancelled.discard(run['id'])
            run['status'] = ('cancelled' if cancelled else 'completed'
                             if all(step['status'] == 'completed' for step in run['steps']) else 'failed')
            self.save()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, payload, status=200, mime='application/json; charset=utf-8'):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def route(self, method):
        host = f'127.0.0.1:{self.server.server_port}'
        if self.headers.get('Host') != host:
            return self.respond(dict(error='仅接受本机回环地址。'), 403)
        path = urlsplit(self.path).path
        desk = self.server.desk
        try:
            if method != 'GET' and self.headers.get('Origin') != 'http://' + host:
                return self.respond(dict(error='请从本机工作台页面发起请求。'), 403)
            if method == 'GET':
                if path == '/api/workflows':
                    return self.respond(workflow_config.templates(ROOT / 'config' / 'workflows.json'))
                match = re.fullmatch(r'/api/runs/([a-f0-9]{16})', path)
                if match:
                    with desk.lock:
                        run = next((r for r in desk.runs if r['id'] == match[1]), None)
                        return self.respond(run) if run else self.respond(dict(error='任务不存在。'), 404)
                if path == '/healthz':
                    return self.respond(dict(app='multi-model-hub'))
                if path == '/api/state':
                    return self.respond(desk.snapshot())
                file = (WEB / (path.lstrip('/') or 'index.html')).resolve()
                if not file.is_relative_to(WEB) or not file.is_file():
                    return self.respond(dict(error='页面不存在。'), 404)
                mime = mimetypes.guess_type(file)[0] or 'application/octet-stream'
                return self.respond(file.read_bytes(), mime=mime + ('; charset=utf-8' if mime.startswith('text/') else ''))
            if method == 'POST':
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 <= size <= 160000:
                    raise ValueError('提交内容过长。')
                body = json.loads(self.rfile.read(size) or b'{}')
                if not isinstance(body, dict):
                    raise ValueError('无效的请求内容。')
                if path == '/api/roles':
                    return self.respond(dict(role=desk.put_role(body)))
                if path == '/api/workflows/plan':
                    with desk.lock:
                        return self.respond(workflow_config.prepare(ROOT / 'config' / 'workflows.json', body, desk.roles))
                if path == '/api/plan':
                    prompt = field(body.get('prompt', ''), '任务需求', 12000, True)
                    return self.respond(dict(steps=make_plan(prompt, copy.deepcopy(desk.roles))))
                if path == '/api/runs':
                    return self.respond(dict(id=desk.start(body)), 201)
                cancel = re.fullmatch(r'/api/runs/([a-f0-9]{16})/cancel', path)
                if cancel:
                    desk.cancel(cancel[1])
                    return self.respond(dict(ok=True))
            if method == 'DELETE':
                match = re.fullmatch(r'/api/roles/([a-z0-9_-]+)', path)
                if match:
                    desk.delete_role(match[1])
                    return self.respond(dict(ok=True))
            return self.respond(dict(error='操作不存在。'), 404)
        except (ValueError, TypeError) as exc:
            return self.respond(dict(error=str(exc)), 400)
        except OSError as exc:
            return self.respond(dict(error=f'本地文件操作失败：{exc}'), 500)

    def do_GET(self):
        self.route('GET')

    def do_POST(self):
        self.route('POST')

    def do_DELETE(self):
        self.route('DELETE')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=DEFAULT_PORT)
    parser.add_argument('--data', type=Path, default=ROOT / '运行记录')
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError:
        if args.open:
            from urllib.request import urlopen
            try:
                with urlopen(f'http://127.0.0.1:{args.port}/healthz', timeout=2) as res:
                    if json.load(res).get('app') == 'multi-model-hub':
                        webbrowser.open(f'http://127.0.0.1:{args.port}/')
                        return
            except (OSError, ValueError):
                pass
        raise
    with server:
        server.desk = Desk(args.data)
        url = f'http://127.0.0.1:{server.server_port}/'
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            with server.desk.lock:
                for process in server.desk.processes.values():
                    stop_process(process)


if __name__ == '__main__':
    main()
