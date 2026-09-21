from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
SECRET_RE = re.compile(
    r"(?ix)("
    r"authorization\s*[\"']?\s*[:=]\s*[\"']?\s*(?:bearer\s+)?|"
    r"(?:access[_-]?token|refresh[_-]?token|id[_-]?token|api[_-]?key|"
    r"client[_-]?secret|password|passwd|cookie)\s*[\"']?\s*[:=]\s*[\"']?\s*|"
    r"bearer\s+"
    r")([^\"'\s,;}\]]+)"
)
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?"
    r"-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)


@dataclass(frozen=True)
class AdminProject:
    id: str
    name: str
    path: str
    machine: str = "pc-admin"
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def matches(self, value: str) -> bool:
        needle = _normalise(value)
        candidates = (self.id, self.name, *self.aliases)
        return any(needle == _normalise(item) for item in candidates if item)


def parse_admin_projects(raw, default_machine: str = "pc-admin") -> list[AdminProject]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        try:
            values = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"管理员项目配置不是有效 JSON: {exc.msg}") from exc
    else:
        values = raw
    if not isinstance(values, list):
        raise ValueError("管理员项目配置必须是数组")

    projects: list[AdminProject] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("管理员项目条目必须是对象")
        project_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or project_id).strip()
        path = str(item.get("path") or "").strip()
        machine = str(item.get("machine") or default_machine).strip()
        aliases_raw = item.get("aliases") or []
        if isinstance(aliases_raw, str):
            aliases_raw = re.split(r"[,，;；]", aliases_raw)
        if not isinstance(aliases_raw, (list, tuple)):
            raise ValueError(f"管理员项目 {project_id or '<空>'} 的别名必须是数组或字符串")
        if not PROJECT_ID_RE.fullmatch(project_id):
            raise ValueError(f"无效的管理员项目 ID: {project_id or '<空>'}")
        if project_id in seen:
            raise ValueError(f"重复的管理员项目 ID: {project_id}")
        if (
            not name
            or not path.startswith("/")
            or path == "/"
            or ".." in path.split("/")
            or not PROJECT_ID_RE.fullmatch(machine)
        ):
            raise ValueError(f"管理员项目 {project_id} 缺少名称、绝对路径或节点")
        aliases = tuple(str(value).strip() for value in aliases_raw if str(value).strip())
        projects.append(AdminProject(project_id, name, path, machine, aliases))
        seen.add(project_id)
    return projects


def find_project(projects: list[AdminProject], value: str) -> AdminProject | None:
    query = _normalise(value)
    if not query:
        return None
    exact = [project for project in projects if project.matches(query)]
    if len(exact) == 1:
        return exact[0]
    partial = []
    for project in projects:
        candidates = (project.id, project.name, *project.aliases)
        if any(query in _normalise(item) or _normalise(item) in query for item in candidates if item):
            partial.append(project)
    return partial[0] if len(partial) == 1 else None


def parse_admin_action(text: str) -> tuple[str, str]:
    value = (text or "").strip()
    normal = _normalise(value)
    if normal in {"项目", "项目列表", "换项目", "切换项目", "选择项目"}:
        return "projects", ""
    if normal in {"进度", "状态", "当前", "现在怎么样", "做到哪了"}:
        return "status", ""
    if normal in {"停止", "取消", "停止任务", "取消任务", "别做了"}:
        return "stop", ""
    if normal in {"新对话", "新任务", "重新开始", "开新对话"}:
        return "new_task", ""
    if normal in {"服务器", "切到服务器", "服务器模式"}:
        return "server", ""
    if normal in {"电脑", "切到电脑", "电脑模式", "本地项目"}:
        return "pc", ""
    if re.fullmatch(r"\d{1,2}", normal):
        return "number", normal
    match = re.match(r"^(?:切换到|切到|打开|选择)\s*(.+?)(?:项目)?$", value, re.I)
    if match:
        return "select_project", match.group(1).strip()
    return "message", value


def format_project_menu(projects: list[AdminProject], current_id: str = "") -> str:
    if not projects:
        return "电脑管理员项目还没有配置。"
    lines = ["请选择项目，直接回复数字："]
    for index, project in enumerate(projects, 1):
        current = "（当前）" if project.id == current_id else ""
        lines.append(f"{index}. {project.name}{current}")
    lines.append("也可以直接说“打开 项目名”。")
    return "\n".join(lines)


def short_task_title(text: str, fallback: str = "新任务") -> str:
    compact = re.sub(r"\s+", " ", (text or "").strip())
    return (compact[:32] or fallback).strip()


def sanitise_error(value: object, limit: int = 900) -> str:
    text = str(value or "未知错误").replace("\x00", "")
    text = PRIVATE_KEY_RE.sub("[已隐藏的密钥内容]", text)
    text = SECRET_RE.sub(lambda match: f"{match.group(1)}[已隐藏]", text)
    text = re.sub(r"(?i)(token|secret|key)=([A-Za-z0-9._~+/-]{12,})", r"\1=[已隐藏]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] or "未知错误"


def _normalise(value: str) -> str:
    return re.sub(r"[\s/：:，,。.!！?？_-]+", "", str(value or "")).lower()
