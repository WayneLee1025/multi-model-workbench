"""Run bounded Claude Code role tasks through the installed CLI."""

from functools import lru_cache
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


DEFAULT_MODEL = 'claude-opus-5-5'
LABEL = 'Claude Code'
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@:/+-]{0,127}')
READ_TOOLS = ('Read', 'Glob', 'Grep')
WRITE_TOOLS = ('Edit', 'Write')
RESTRICTIONS = ('--restricted', '--strict-mcp-config', '--safe-mode')
BUILTIN_PLUGIN_NAMES = {'cc-plugin-agents-md', 'cc-plugin-privacy', 'cc-plugin-plugin-authoring'}
SCHEMA = {
    'type': 'object',
    'properties': {
        'outcome': {'type': 'string', 'enum': ['completed', 'blocked']},
        'report': {'type': 'string'},
    },
    'required': ['outcome', 'report'],
    'additionalProperties': False,
}
SETTINGS = {
    'permissions': {
        'blockReadsOutsideWorkingDirectories': True,
        'blockWritesOutsideWorkingDirectories': True,
        'denyInsteadOfPrompting': True,
    },
}


def _command_path():
    if sys.platform != 'win32':
        return shutil.which('claude')
    executable = shutil.which('claude.exe')
    if executable:
        return executable
    # The Windows npm launcher points to this native binary. Calling the binary
    # directly keeps user input outside cmd.exe and PowerShell parsing.
    launcher = shutil.which('claude.cmd') or shutil.which('claude.ps1')
    if launcher:
        binary = Path(launcher).parent / 'node_modules/@anthropic-ai/claude-code/bin/claude.exe'
        if binary.is_file():
            return str(binary)
    return None


@lru_cache(maxsize=1)
def _probe(executable, interval):
    try:
        help_result = subprocess.run(
            [executable, '--help'], capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=5,
        )
        required_flags = (*RESTRICTIONS, '--permission-prompts', '--json-schema')
        if help_result.returncode or any(flag not in help_result.stdout for flag in required_flags):
            return False, '本机 Claude Code 缺少限定工具模式或结构化回执所需的命令参数。'
        status = subprocess.run(
            [executable, *RESTRICTIONS, 'auth', 'status'], capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=5,
        )
        decoded = json.loads(status.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False, '无法读取 Claude Code 的本机认证状态。'
    if status.returncode or not isinstance(decoded, dict) or not decoded.get('loggedIn'):
        return False, '限定模式未检测到 Claude Code 认证，请从已配置认证的终端启动调度台。'
    return True, '检测到已安装且已认证的 Claude Code，可派单。具体模型由运行回执确认。'


def inspect_runtime():
    executable = _command_path()
    if executable:
        available, detail = _probe(executable, time.monotonic() // 30)
    else:
        available, detail = False, 'PATH 中找不到可直接运行的 Claude Code。'
    return {
        'available': available, 'label': LABEL, 'detail': detail,
        'models': [DEFAULT_MODEL], 'writeAvailable': available,
        'writeDetail': '当前项目内可使用文件读写工具。命令行和外部连接器未启用。',
    }


def preflight(model, access, runtime):
    if not runtime.get('available'):
        return runtime.get('detail') or 'Claude Code 当前不可用。'
    if not MODEL_ID.fullmatch(model or DEFAULT_MODEL):
        return 'Claude Code 模型 ID 格式不正确。'
    if access not in ('read-only', 'workspace-write'):
        return '此职位的 Claude Code 权限不受支持。'
    return ''


def _run_error(result, category, stderr):
    code = str(result.get('api_error_status') or result.get('status') or '')
    # Never relay raw gateway errors, stack traces, URLs, or auth diagnostics.
    error_text = ' '.join(str(value) for value in (category, result.get('errors'), stderr)).lower()
    if code in ('401', '403') or 'authentication' in error_text or 'unauthorized' in error_text:
        return 'Claude Code 认证失败，请核对当前登录或连接。'
    if code == '404' or 'model_not_found' in error_text or 'model not found' in error_text:
        return 'Claude Code 当前连接未提供此模型，请核对模型 ID 和服务权限。'
    if code == '429' or 'rate_limit' in error_text or 'rate limit' in error_text:
        return 'Claude Code 请求触发限流，稍后可重试。'
    if code == '402' or 'billing_error' in error_text or 'credit balance' in error_text:
        return 'Claude Code 账户或其连接的服务额度不足。'
    if 'timeout' in error_text or '超时' in error_text:
        return 'Claude Code 执行超时。'
    if 'canceled' in error_text or 'cancelled' in error_text or '取消' in error_text:
        return 'Claude Code 执行已取消。'
    return 'Claude Code 未能完成本次执行，请检查模型连接、工作目录和权限。'


def _read_result(returncode, stdout, stderr, requested, permitted_tools):
    result = {}
    actual = ''
    category = ''
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get('type')
        if kind == 'system' and event.get('subtype') == 'init':
            allowed = {*permitted_tools, 'StructuredOutput'}
            if set(event.get('tools') or ()) - allowed or event.get('mcp_servers'):
                return '', 'Claude Code 加载了本次调度范围外的工具，本次回执未采用。', ''
            # Safe mode keeps these packaged plugins. Reject external plugins,
            # including any using the same display name as a packaged plugin.
            for plugin in event.get('plugins') or ():
                name = plugin.get('name') if isinstance(plugin, dict) else None
                if (
                    name not in BUILTIN_PLUGIN_NAMES or plugin.get('path') != 'builtin'
                    or plugin.get('source') != name + '@builtin'
                ):
                    return '', 'Claude Code 加载了本次调度范围外的插件，本次回执未采用。', ''
        if event.get('error'):
            category = str(event['error'])
        if kind == 'assistant':
            message = event.get('message') or {}
            served = message.get('model')
            if isinstance(served, str) and MODEL_ID.fullmatch(served) and served != 'synthetic':
                actual = served
        if kind == 'result':
            result = event

    if returncode or result.get('is_error') or result.get('subtype') != 'success':
        return '', _run_error(result, category, stderr), actual
    if not actual:
        usage = result.get('modelUsage')
        if isinstance(usage, dict) and len(usage) == 1:
            served = next(iter(usage))
            if MODEL_ID.fullmatch(served):
                actual = served
    if actual != requested:
        if actual:
            return '', 'Claude Code 返回的实际模型与所选模型不同。', actual
        return '', 'Claude Code 未返回可核实的实际模型。', ''
    payload = result.get('structured_output')
    if not isinstance(payload, dict) or not isinstance(payload.get('report'), str):
        return '', 'Claude Code 未返回调度台需要的结构化回执。', actual
    report = payload['report'].strip()
    if payload.get('outcome') == 'blocked':
        return '', report or 'Claude Code 报告步骤受阻。', actual
    if payload.get('outcome') != 'completed' or not report:
        return '', 'Claude Code 回执缺少执行结果。', actual
    if result.get('permission_denials'):
        return '', 'Claude Code 遇到超出当前授权的工具操作。', actual
    return report, '', actual


def execute(*, model, access, workspace, prompt, invoke, text_only=False):
    requested = model or DEFAULT_MODEL
    error = preflight(requested, access, inspect_runtime())
    if error:
        return '', error, ''
    executable = _command_path()
    if not executable:
        return '', 'Claude Code 程序已经不可用。', ''
    try:
        directory = Path(workspace).resolve(strict=True)
    except (OSError, RuntimeError):
        return '', 'Claude Code 工作目录不存在或不可访问。', ''
    if not directory.is_dir() or str(directory).startswith(('\\\\', '//')):
        return '', 'Claude Code 需要可访问的本地工作目录。', ''
    permitted_tools = () if text_only else READ_TOOLS
    permission_mode = 'dontAsk'
    if access == 'workspace-write':
        permitted_tools += WRITE_TOOLS
        permission_mode = 'acceptEdits'
    command = [
        executable, '-p', '--verbose', '--output-format', 'stream-json', '--no-session-persistence',
        '--model', requested, *RESTRICTIONS,
        '--settings', json.dumps(SETTINGS), '--permission-mode', permission_mode,
        '--permission-prompts', 'none', '--tools', ','.join(permitted_tools),
        '--disable-slash-commands', '--disallowedTools', 'mcp__*',
        '--json-schema', json.dumps(SCHEMA),
    ]
    returncode, stdout, stderr = invoke(command, prompt, cwd=str(directory))
    return _read_result(returncode, stdout, stderr, requested, permitted_tools)
