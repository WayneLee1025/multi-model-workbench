"""Antigravity CLI adapter for text-only role dispatch."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


LABEL = 'Antigravity'
DEFAULT_MODEL = 'gemini-4-hydrogen-medium'
RECEIPT_SCHEMA = {
    'type': 'object',
    'properties': {
        'outcome': {'type': 'string', 'enum': ['completed', 'blocked']},
        'report': {'type': 'string'},
    },
    'required': ['outcome', 'report'],
    'additionalProperties': False,
}
TEXT_ONLY_SETTINGS = {
    'toolPermission': 'strict',
    'permissions': {
        'deny': [
            'read_file(*)', 'write_file(*)', 'command(*)', 'unsandboxed(*)',
            'read_url(*)', 'execute_url(*)', 'mcp(*)',
        ],
    },
}
MODEL_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._/-]{0,159}\Z')


def inspect_runtime():
    executable = shutil.which('agy')
    runtime = {
        'available': False, 'label': LABEL, 'models': [],
        'detail': 'PATH 中找不到 agy CLI。', 'executable': executable,
    }
    if not executable:
        return runtime

    try:
        with tempfile.TemporaryDirectory(prefix='agent-desk-agy-models-') as scratch:
            result = subprocess.run(
                [executable, 'models'],
                cwd=scratch,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                check=False,
            )
    except subprocess.TimeoutExpired:
        runtime['detail'] = 'agy 已安装，查询登录账户的模型列表超时。'
        return runtime
    except OSError:
        runtime['detail'] = 'agy 已找到，当前无法启动。'
        return runtime

    if result.returncode:
        runtime['detail'] = 'agy 无法读取模型列表，请检查 Antigravity 登录和网络。'
        return runtime

    models = {}
    for line in result.stdout.splitlines():
        key, separator, display_name = line.partition('\t')
        if separator and MODEL_ID.fullmatch(key.strip()):
            models[key.strip()] = display_name.strip()
    runtime['models'] = list(models)
    runtime['model_labels'] = models
    if not models:
        runtime['detail'] = 'agy 已启动，当前未返回可识别的模型。'
        return runtime

    runtime['available'] = True
    runtime['detail'] = f'当前账户列出 {len(models)} 个可选模型。该通道接收任务文字与前序回执，返回文本。'
    runtime.pop('executable', None)
    return runtime


def preflight(model, access, runtime):
    if access != 'read-only':
        return 'Antigravity 当前只接收文本并返回回执，此职位配置的工作区写入权限无法在此通道执行。'
    if not runtime.get('available'):
        return runtime.get('detail') or 'Antigravity 暂不可用。'
    selected = model or DEFAULT_MODEL
    if selected not in runtime.get('models', []):
        return f'Antigravity 当前账户的模型列表未提供 {selected}。'
    return ''


def _request(command, prompt, invoke, scratch):
    stdin = json.dumps({'event': 'user', 'message': {'content': prompt}}) + '\n'
    code, stdout, stderr = invoke(command, stdin, cwd=scratch, timeout=900)
    initialization = {}
    result = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get('event') == 'init' and isinstance(event.get('init'), dict):
            initialization = event['init']
        if event.get('event') == 'result' and isinstance(event.get('result'), dict):
            result = event['result']
    return code, initialization, result, stderr


def _failure(code, result, stderr):
    diagnostic = (str((result or {}).get('error') or '') + ' ' + (stderr or '')).lower()
    if 'invalid model' in diagnostic or 'unknown model' in diagnostic:
        return 'Antigravity 拒绝了指定模型。请刷新工作台里的模型列表。'
    if any(word in diagnostic for word in ('login', 'authenticat', 'unauthorized')):
        return 'Antigravity 登录状态需要确认。'
    if any(word in diagnostic for word in ('quota', 'rate limit', 'resource_exhausted')):
        return 'Antigravity 已达到模型用量上限。'
    if 'timeout' in diagnostic or 'timed out' in diagnostic:
        return 'Antigravity 请求超时。'
    if code:
        return f'Antigravity 执行失败，CLI 返回状态码 {code}。'
    return 'Antigravity 未返回成功的结果事件。'


def execute(*, model, access, workspace, prompt, invoke):
    # The native adapter only gets message text, without the chosen workspace.
    selected = model or DEFAULT_MODEL
    if access != 'read-only':
        return '', 'Antigravity 当前只支持文本任务。', ''
    if not MODEL_ID.fullmatch(selected):
        return '', 'Antigravity 模型 ID 无效。', ''
    executable = shutil.which('agy')
    if not executable:
        return '', 'PATH 中找不到 agy CLI。', ''

    with tempfile.TemporaryDirectory(prefix='agent-desk-agy-run-') as scratch:
        settings_path = Path(scratch) / 'session-settings.json'
        settings_path.write_text(json.dumps(TEXT_ONLY_SETTINGS), encoding='utf-8')
        command = [
            executable, '--input-format', 'stream-json', '--output-format', 'stream-json',
            '--disable-slash-commands', '--mode', 'plan', '--sandbox',
            '--settings', str(settings_path), '--model', selected,
            '--json-schema', json.dumps(RECEIPT_SCHEMA), '--print-timeout', '14m',
        ]
        bounded_prompt = (
            'This Antigravity session only receives text. Do not use tools. '
            'If the task needs unavailable files or external access, report the obstacle. '
            'Return the structured outcome and report.\n\n' + prompt
        )
        code, initialization, result, stderr = _request(command, bounded_prompt, invoke, scratch)

    actual_model = initialization.get('model')
    if not isinstance(actual_model, str):
        actual_model = ''
    if code or not result or result.get('status') != 'SUCCESS':
        return '', _failure(code, result, stderr), actual_model
    if initialization.get('permission_mode') != 'strict':
        return '', 'Antigravity 没有确认本次会话启用了 strict 权限。', actual_model
    if actual_model != selected:
        return '', 'Antigravity 回执没有确认使用指定的模型。', actual_model

    receipt = result.get('structured_output')
    if not isinstance(receipt, dict):
        # Older CLI versions may place schema-constrained JSON in response.
        try:
            receipt = json.loads(result.get('response') or '')
        except (TypeError, ValueError):
            receipt = None
    if not isinstance(receipt, dict):
        return '', 'Antigravity 未返回结构化职位回执。', actual_model
    report = receipt.get('report')
    outcome = receipt.get('outcome')
    if not isinstance(report, str) or not report.strip() or outcome not in ('completed', 'blocked'):
        return '', 'Antigravity 的职位回执缺少有效的执行状态或报告。', actual_model
    if outcome == 'blocked':
        return '', report.strip(), actual_model
    return report.strip(), '', actual_model
