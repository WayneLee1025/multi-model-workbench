"""Load user-editable role bindings and business-independent workflow templates."""
import copy
import json
import re


def load(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'读取配置 {path.name} 失败：{exc}') from exc


def seed_roles(path):
    roles = load(path)
    if not isinstance(roles, list) or not roles:
        raise ValueError('roles.json 需要至少一个岗位。')
    ids, names = set(), set()
    for role in roles:
        if not isinstance(role, dict) or not all(isinstance(role.get(key), str) and role[key].strip()
                for key in ('id', 'name', 'description', 'model', 'engine', 'access')):
            raise ValueError('岗位需要 id、name、description、engine、model、access。')
        if not re.fullmatch(r'[a-z0-9_-]+', role['id']) or role['id'] in ids or role['name'] in names:
            raise ValueError('岗位 ID 需为唯一的小写标识，岗位名称不能重复。')
        if role['engine'] not in ('claude', 'antigravity', 'codex') or role['access'] not in ('workspace-write', 'read-only'):
            raise ValueError(f"无法识别岗位 {role['id']} 的引擎或权限。")
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_./-]{0,119}', role['model']):
            raise ValueError(f"请核对 {role['name']} 的模型 ID。")
        if role['engine'] == 'antigravity' and role['access'] != 'read-only':
            raise ValueError('Antigravity 岗位仅接收文字。')
        ids.add(role['id'])
        names.add(role['name'])
        role['model_label'] = role['model']
    return roles


def templates(path):
    flows = load(path)
    if not isinstance(flows, dict) or not flows:
        raise ValueError('workflows.json 需要至少一个模板。')
    for key, flow in flows.items():
        if not isinstance(flow, dict) or not isinstance(flow.get('name'), str) or not flow['name'].strip():
            raise ValueError(f'模板 {key} 缺少名称。')
        steps = flow.get('steps')
        if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
            raise ValueError(f'模板 {key} 需要 1 至 12 个步骤。')
        for step in steps:
            if (not isinstance(step, dict) or type(step.get('phase')) is not int or not 1 <= step['phase'] <= 12
                    or not isinstance(step.get('role'), str) or not isinstance(step.get('task'), str)
                    or not 1 <= len(step['task'].strip()) <= 4000):
                raise ValueError(f'模板 {key} 的步骤需要有效的 role、phase、task。')
    return flows


def prepare(path, body, roles):
    brief = body.get('brief')
    if not isinstance(brief, str) or not 1 <= len(brief.strip()) <= 9000:
        raise ValueError('请提供 1 至 9000 字的任务说明及可共享材料。')
    flow = templates(path).get(body.get('template'))
    if flow is None:
        raise ValueError('模板不存在，请刷新列表。')
    by_id = {r['id']: r for r in roles}
    steps = []
    for step in flow['steps']:
        role = by_id.get(step['role'])
        if role is None:
            raise ValueError(f"模板引用的岗位 {step['role']} 不存在，请调整岗位或模板。")
        steps.append(dict(role=copy.deepcopy(role), phase=step['phase'], task=step['task']))
    return dict(prompt=flow['name'] + '\n' + brief.strip(), steps=steps)
