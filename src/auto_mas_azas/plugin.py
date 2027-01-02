"""只声明本机自动代理能力，账号和任务组由助手管理。"""

import asyncio
from datetime import datetime
from inspect import signature
from typing import Annotated

from auto_mas_core import (
    AutoProxyWorker,
    ConfigCollection,
    FolderPath,
    History,
    ScriptAdapterPlugin,
    ScriptEntry,
    ScriptTypeDecl,
    TaskMode,
    UiVisibility,
    UserEntry,
    UserExpander,
    collection,
    plugin_route,
    select,
    ui,
)
from auto_mas_core.host.models_schema import ComboBoxItem, ComboBoxOut, HistoryWrite
from auto_mas_core.host.utils import is_admin
from pydantic import Field

from . import runtime
from .runtime import DEFAULT_GROUP, ROTATION, ContractError, Target, run_daily

LABELS = {
    "success": "成功",
    "failed": "失败",
    "partial_failed": "部分失败",
    "cancelled": "已取消",
    "timeout": "超时",
    "not_started": "未启动",
    "skipped": "已跳过",
    "unknown": "结果未知",
}


# 托管和账号的游戏绑定类型由宿主定义。旧 SDK 共用一种类型，新 SDK 分别声明。
def binding_type(entry):
    field = entry.model_fields.get("game")
    if field is None or not callable(field.annotation):
        raise ImportError(f"AUTO-MAS 缺少可用的 {entry.__name__}.game 绑定，请核对宿主与插件")
    return field.annotation


AccountGameBinding = binding_type(UserEntry)
GameBinding = binding_type(ScriptEntry)


class AzasUser(UserEntry):
    game: Annotated[AccountGameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=AccountGameBinding
    )


def migrate_selection(payload):
    """仅处理旧版账号配置，新版托管选择始终优先。"""
    info = payload.get("info", {})
    if not isinstance(info, dict) or "task_group" in info:
        return payload
    users = payload.get("users", {})
    if not isinstance(users, dict) or not isinstance(users.get("data"), dict):
        return payload
    old = {
        user["selection"]["task_group"]
        for user in users["data"].values()
        if isinstance(user, dict)
        and isinstance(user.get("selection"), dict)
        and isinstance(user["selection"].get("task_group"), str)
        and user["selection"]["task_group"]
    }
    if not old:
        return payload
    value = "原账号任务组不一致，请重新选择"
    if len(old) == 1:
        key = old.pop()
        value = key if key != ROTATION else "请重新选择任务组"
        try:
            groups = Target.installed(info.get("root_path")).saved_groups()
            matches = [ident for ident, name in groups.items() if key in (ident, name)]
            if len(matches) == 1:
                ident = matches[0]
                value = DEFAULT_GROUP if groups[ident] == DEFAULT_GROUP else ident
            elif matches:
                value = "原任务组不唯一，请重新选择"
        except (ContractError, OSError, ValueError, TypeError, RecursionError):
            # 旧目录暂不可用时保留原值，运行前仍须通过标识校验。
            pass
    return {**payload, "info": {**info, "task_group": value}}


_GROUP_LAYOUT = ui(span=12) if "span" in signature(ui).parameters else ui()


class AzasScript(ScriptEntry):
    game: Annotated[GameBinding, ui(visibility=UiVisibility.HIDE)] = Field(
        default_factory=GameBinding
    )

    class Settings(ScriptEntry.Info):
        name: str = "蔚蓝助手"
        root_path: FolderPath = Field(default=None, description="蔚蓝助手程序目录")
        minutes: Annotated[int, _GROUP_LAYOUT] = Field(
            default=120, ge=1, le=1440, description="超时后请求安全停止（分钟）"
        )
        task_group: Annotated[
            str,
            select(option_source="task-groups", depends_on={"folder": "info.root_path"}),
            _GROUP_LAYOUT,
        ] = Field(default=DEFAULT_GROUP, description="一条龙任务组")

    info: Settings = Field(default_factory=Settings)
    users: ConfigCollection[AzasUser] = collection(AzasUser)

    async def _activate_from_payload(self, payload, *, regenerate_uuids=False):
        # 宿主逐分组加载。须在旧账号的 selection 字段被忽略前做跨层迁移。
        await super()._activate_from_payload(
            migrate_selection(payload or {}), regenerate_uuids=regenerate_uuids
        )


def task_summary(item):
    detail = item.get("detail")
    label = LABELS[item["status"]]
    text = ""
    if isinstance(detail, dict):
        skipped = detail.get("skipped") is True
        if item["status"] == "success" and skipped:
            label = "按条件跳过"
        if isinstance(detail.get("text"), str) and (item["status"] == "success" or not skipped):
            text = " ".join(detail["text"].split())[:160]
    if item["status"] == "skipped" and item.get("reasonCode") == "recovered_after_failure":
        label = "失败后已恢复"
        if not text:
            text = "操作结果请核对助手日志"
    line = (
        f"{item['order']}. {item['name']} · {label} · {(item.get('durationMs') or 0) / 1000:.1f} 秒"
    )
    return f"{line} · {text}" if text else line


def execution_summary(result):
    tasks = result["tasks"]
    state = LABELS[result["status"]]
    if result.get("taskGroupId") != ROTATION:
        return f"蔚蓝助手{state}，共 {len(tasks)} 项", tuple(task_summary(t) for t in tasks)
    accounts = [t for t in tasks if t["taskId"] == "rotation-account"]
    done = sum(t["status"] == "success" for t in accounts)
    waiting = sum(t["status"] == "not_started" for t in accounts)
    reason = f"多账号轮换成功 {done}/{len(accounts)}"
    if result["status"] != "success":
        reason = f"多账号轮换{state}，成功 {done}/{len(accounts)}，未开始 {waiting}"
    details = []
    for row in tasks:
        details.append(task_summary(row))
        if child := row.get("group"):
            details.extend("　" + task_summary(t) for t in child["tasks"])
    return reason, tuple(details)


class AzasWorker(AutoProxyWorker):
    async def main_logic(self):
        self.started = datetime.now().astimezone()
        info = self.expander.script_config.info
        details = ()
        status = "异常"
        try:
            if not is_admin():
                raise ContractError("请以管理员身份运行 AUTO-MAS，助手未启动")
            target = Target.installed(info.root_path)
            result = await run_daily(target, info.task_group, timeout=info.minutes * 60)
            reason, details = execution_summary(result)
            if result["status"] != "success":
                code = result.get("reasonCode")
                reason += {
                    "configuration_required": "，请先在助手中保存任务配置",
                    "cleanup_failed": "，收尾未确认",
                    "start_rejected": "，任务组为空或启动条件不满足",
                    "task_failed": "，有任务未完成",
                    "recovered_after_failure": "，异常后已恢复并继续",
                    "execution_error": "，执行异常",
                    "stopped_before_start": "，已在启动前停止",
                }.get(code, "")
                if result.get("hasUnconfirmedActions"):
                    reason += "，请核对游戏内操作"
            status = {"success": "完成", "cancelled": "已取消"}.get(result["status"], "异常")
        except TimeoutError:
            reason = "等待助手超时，请先核对本轮结果，未自动重试"
        except ContractError as exc:
            reason = str(exc)
        except (ValueError, KeyError, TypeError, OSError):
            reason = "程序路径、运行权限或本轮报告无效"
        self.user_info.set_completion_details(details)
        self.summary = "\n".join((reason, *details))
        await self.expander.record_user_state(self.user_info, status=status, reason=reason)

    async def finish(self):
        user = self.user_info
        requested = self.cancelled or self.task_info.info.status == "cancelled"
        cancelled = requested or user.status == "已取消"
        message = "用户取消托管，请核对本轮收尾" if requested else user.info.result
        summary = getattr(self, "summary", message)
        if requested and summary != message:
            summary = message + "\n助手返回信息\n" + summary
        record = HistoryWrite(
            time=getattr(self, "started", datetime.now().astimezone()),
            username=user.name,
            script_name=self.script_info.name,
            status="cancelled" if cancelled else "success" if user.status == "完成" else "error",
            message=message,
            logs=summary,
        )
        try:
            await History.record(record)
        except Exception:
            # 存储端失败不改变助手已经确认的执行结果。
            await self.expander.record_user_state(
                user,
                status="已取消" if cancelled else user.status,
                reason=message + "。历史保存未确认，请核对本轮报告，勿直接重跑",
            )
        else:
            # 宿主取消协程时 main_logic 可能尚未写入账号结果。
            if requested and not hasattr(self, "summary"):
                await self.expander.record_user_state(user, status="已取消", reason=message)


class AzasExpander(UserExpander[AzasScript]):
    async def check(self):
        if len(self.script_info.users) != 1:
            return "请选择一个托管用户。多账号轮换由蔚蓝助手按方案执行"
        # 在派发前核对收尾和汇报所用的调用方式，不执行停止、写历史等有副作用的探测。
        user = next(iter(self.script_info.users.values()))
        for owner, method, args, kwargs in (
            (user, "set_completion_details", ((),), {}),
            (self, "record_user_state", (user,), {"status": "完成", "reason": ""}),
            (History, "record", (None,), {}),
            (runtime, "wait_until_settled", (None,), {}),
        ):
            fn = getattr(owner, method, None)
            try:
                signature(fn).bind(*args, **kwargs)
            except (TypeError, ValueError):
                return f"AUTO-MAS 的 {method} 接口不可用，请核对宿主与插件，助手未启动"
        return None

    def build_worker(self, user, config, *, device=None):
        if device is None:
            return AzasWorker(self, user, config)
        return AzasWorker(self, user, config, device=device)

    async def dispatch_users(self, users):
        await super().dispatch_users(users)
        # 助手主动停止时，先让账号完成历史归档和资源释放，再通知宿主结束本轮。
        if any(user.status == "已取消" for user in users):
            raise asyncio.CancelledError


class AzasPlugin(ScriptAdapterPlugin):
    script_type_key = "AzurAssistant"
    decl = ScriptTypeDecl(
        script_type=AzasScript,
        user_type=AzasUser,
        expander_class=AzasExpander,
        supported_modes=(TaskMode.AUTO_PROXY,),
        # 旧宿主另用显式开关控制游戏管理。游戏由蔚蓝助手自行启动。
        **(
            {"supports_game_binding": False}
            if "supports_game_binding" in signature(ScriptTypeDecl).parameters
            else {}
        ),
    )

    @plugin_route("/options/task-groups")
    async def task_groups(self, request) -> ComboBoxOut:
        folder = request.query_params.get("folder")
        locale = request.query_params.get("locale", "zh").split("_")[0].split("-")[0]
        try:
            groups = await asyncio.to_thread(
                lambda: Target.installed(folder).saved_groups(include_rotation=True)
            )
        except (ContractError, OSError, ValueError, RecursionError):
            message = {
                "en": "Check the AzurAssistant folder and save your task groups, then retry.",
                "ja": "フォルダーを確認し、タスクグループを保存してから再試行してください。",
            }.get(locale, "请检查蔚蓝助手目录，先在助手中保存任务组，再重试。")
            return ComboBoxOut(code=400, status="error", message=message, data=[])
        label = {"en": "Default group", "ja": "既定のグループ"}.get(locale, DEFAULT_GROUP)
        options = [ComboBoxItem(value=DEFAULT_GROUP, label=label)]
        if count := groups.pop(ROTATION, None):
            title = {
                "en": f"Saved rotation ({count} accounts)",
                "ja": f"保存済みのローテーション（{count} アカウント）",
            }.get(locale, f"多账号轮换（助手已保存方案，{count} 个账号）")
            options.append(ComboBoxItem(value=ROTATION, label=title))
        for ident, name in sorted(groups.items(), key=lambda item: item[1]):
            if name != DEFAULT_GROUP:
                options.append(ComboBoxItem(value=ident, label=name))
        return ComboBoxOut(data=options)
