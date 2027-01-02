"""本机单次运行协议。仅读取本次进程自己宣布的结果。"""

import asyncio
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from auto_mas_core.services import wait_until_settled

_ID = re.compile("[0-9a-f]{32}")
_STATES = {"success", "partial_failed", "failed", "cancelled", "timeout", "not_started", "unknown"}
_ACTIVE: dict[Path, asyncio.subprocess.Process | None] = {}


DEFAULT_GROUP = "默认任务组"
ROTATION = "daily-rotation"


class ContractError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ContractError(message)


def check_build(folder):
    """先离线核对清单和托管入口。旧版收到未知参数会显示阻塞对话框。"""
    invalid = "助手版本信息无效，请选择完整的蔚蓝助手程序目录"
    try:
        manifest = folder / "release.json"
        require(manifest.is_file() and manifest.stat().st_size <= 65536, invalid)
        meta = json.loads(manifest.read_bytes())
    except (OSError, ValueError, RecursionError):
        raise ContractError(invalid) from None
    require(
        isinstance(meta, dict)
        and type(meta.get("SchemaVersion")) is int
        and meta["SchemaVersion"] == 1
        and meta.get("Product") == "AzurAssistant"
        and meta.get("Architecture") == "win-x64",
        invalid,
    )
    version = meta.get("ProductVersion")
    require(
        isinstance(version, str)
        and version.strip() == version
        and 0 < len(version) <= 128
        and version.isprintable(),
        invalid,
    )
    number = meta.get("BuildNumber")
    require(type(number) is int and 0 <= number <= 2**63 - 1, invalid)
    require(meta.get("ReleaseId") == (f"v{version}.{number}" if number else "development"), invalid)

    # 同号开发构建也可能没有托管功能。仅读取当前 .NET 主程序集的命令字面量，不加载代码。
    assembly = folder / "AzurAssistant.dll"
    require(
        assembly.is_file()
        and assembly.resolve() == assembly
        and assembly.stat().st_size <= 64 * 1024 * 1024,
        invalid,
    )
    content = assembly.read_bytes()
    require(content.startswith(b"MZ"), invalid)
    for arg in (
        "--list-task-groups",
        "--run-daily",
        "--unattended",
        "--task-group-id",
        "--stop-run",
        "AZAS_RUN",
        "AZAS_RESULT",
    ):
        require(
            arg.encode("utf-16-le") in content,
            f"助手缺少托管接口 {arg}，请核对程序目录，助手未启动",
        )
    return number


def unpack(line):
    try:
        obj = json.loads(line)
    except (ValueError, UnicodeError):
        raise ContractError("助手输出无法解析") from None
    require(
        isinstance(obj, dict)
        and type(obj.get("schemaVersion")) is int
        and obj["schemaVersion"] == 1,
        "无法识别助手托管协议，请核对助手与插件",
    )
    return obj


@dataclass(frozen=True)
class Target:
    executable: Path
    data: Path

    @classmethod
    def installed(cls, folder):
        require(folder is not None, "请先选择包含 AzurAssistant.exe 的目录")
        require(
            Path(folder).is_absolute() and not str(folder).startswith(("\\\\", "//")),
            "请选择本机助手程序目录",
        )
        root = Path(folder).resolve(strict=True)
        exe = root / "AzurAssistant.exe"
        require(
            exe.is_file() and exe.resolve() == exe and not str(exe).startswith("\\\\"),
            "请使用本机蔚蓝助手程序",
        )
        installed = (root / "payload-files.txt").is_file()
        build = check_build(root)
        if installed:
            data = Path(os.environ["LOCALAPPDATA"]) / "AzurAssistant"
        elif build:
            data = root
        else:
            data = next(
                (d for d in [root, *root.parents] if (d / "AzurAssistant.sln").is_file()), root
            )
        return cls(exe, data)

    def saved_groups(self, *, include_rotation=False):
        """仅为设置页读取组名和标识。查看设置时不运行目录中的任何程序。"""
        path = self.data / "settings.json"
        if not path.exists() and (self.executable.parent / "payload-files.txt").is_file():
            path = self.executable.parent / "settings.json"
        require(
            path.is_file() and path.resolve() == path and path.stat().st_size <= 16 * 1024 * 1024,
            "请先在助手中保存任务配置",
        )
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        require(isinstance(data, dict), "任务组配置无效")
        inactive = data.get("InactiveTaskGroups", [])
        require(isinstance(inactive, list) and len(inactive) <= 9, "任务组数量无效")
        groups = {}
        names = set()
        active = {
            "Name": data.get("ActiveTaskGroup", DEFAULT_GROUP),
            "Id": data.get("ActiveTaskGroupId"),
        }
        for item in [active, *inactive]:
            require(isinstance(item, dict), "任务组配置无效")
            name, ident = item.get("Name"), item.get("Id")
            require(
                isinstance(name, str) and name.strip() and name.lower() not in names,
                "任务组名称无效",
            )
            names.add(name.lower())
            if ident is None:
                # 与助手 DailyCommands.Group 一致，兼容未分配固定标识的旧配置。
                ident = "legacy-" + hashlib.sha256(name.encode("utf-8")).hexdigest()
            else:
                require(
                    isinstance(ident, str) and re.fullmatch("[a-fA-F0-9]{32}", ident),
                    "任务组标识无效",
                )
            require(all(ident.lower() != key.lower() for key in groups), "任务组标识冲突")
            groups[ident] = name
        require(DEFAULT_GROUP in groups.values(), "默认任务组不存在")
        if include_rotation and data.get("GameMode", "Local") == "Local":
            # 这里只判断是否提供入口。运行前由助手校验所有账号、任务组和结束设置。
            plan = data.get("DailyRotation")
            queue = plan.get("Queue") if isinstance(plan, dict) else None
            if isinstance(queue, list) and 2 <= len(queue) <= 10:
                count = sum(isinstance(r, dict) and r.get("Included") is True for r in queue)
                assembly = self.executable.with_name("AzurAssistant.dll")
                if count >= 2 and "--rotation".encode("utf-16-le") in assembly.read_bytes():
                    groups[ROTATION] = str(count)
        return groups

    async def launch(self, *args):
        require(self == Target.installed(self.executable.parent), "助手目录已变化，请重新选择")
        return await asyncio.create_subprocess_exec(
            str(self.executable),
            *args,
            cwd=self.executable.parent,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=1024 * 1024,
        )

    async def request(self, *args):
        proc = await self.launch(*args)
        reply, _ = await asyncio.wait_for(proc.communicate(), 20)
        records = [line for line in reply.splitlines() if line.startswith(b"{")]
        require(len(records) == 1, "助手未返回唯一的托管响应，请核对助手接口与管理员权限")
        message = unpack(records[0])
        require(message.get("error") != "elevation_required", "请先以管理员身份运行 AUTO-MAS")
        require(message.get("error") != "configuration_required", "请先在助手中保存任务配置")
        require(message.get("error") != "invalid_configuration", "任务组配置无效，请在助手中核对")
        require(proc.returncode == 0 and not message.get("error"), "助手拒绝请求")
        return message

    async def select_group(self, key):
        response = await self.request("--list-task-groups")
        if key == ROTATION:
            count = response.get("rotationCount")
            require(
                type(count) is int and 2 <= count <= 10,
                "请使用支持轮换的本地助手并核对已保存的多账号方案，未启动",
            )
            return ROTATION
        groups = response.get("groups")
        require(
            isinstance(groups, list)
            and all(
                isinstance(g, dict)
                and isinstance(g.get("name"), str)
                and g["name"].strip()
                and isinstance(g.get("id"), str)
                and g["id"].strip()
                and type(g.get("isDefault")) is bool
                for g in groups
            ),
            "任务组格式无效",
        )
        require(len({g["id"].lower() for g in groups}) == len(groups), "任务组标识冲突")
        # 运行前信任助手实时返回的列表。已选自定义组只匹配标识，不按同名组回退。
        if not key or key == DEFAULT_GROUP:
            candidates = [g for g in groups if g["isDefault"]]
        else:
            candidates = [g for g in groups if g["id"] == key]
        require(len(candidates) == 1, "任务组已失效，请在托管设置中重新选择一条龙任务组")
        require(candidates[0]["id"] != ROTATION, "任务组标识与轮换模式冲突")
        return candidates[0]["id"]

    def location(self, header):
        ident = header.get("runId")
        require(isinstance(ident, str) and _ID.fullmatch(ident), "运行标识无效")
        path = self.data / "reports" / "daily" / (ident + ".json")
        require(
            isinstance(header.get("reportPath"), str)
            and Path(header["reportPath"]) == path
            and path.resolve() == path,
            "报告位置异常",
        )
        return path


def validate_steps(tasks, ids):
    for i, task in enumerate(tasks, 1):
        require(
            isinstance(task, dict)
            and type(task.get("order")) is int
            and task["order"] == i
            and isinstance(task.get("name"), str)
            and task["name"].strip()
            and isinstance(task.get("taskId"), str)
            and (
                (type(task.get("durationMs")) is int and task["durationMs"] >= 0)
                or (task.get("durationMs") is None and task.get("status") != "success")
            )
            and task.get("status") in _STATES | {"skipped"}
            and isinstance(task.get("executionId"), str)
            and _ID.fullmatch(task["executionId"])
            and task["executionId"] not in ids
            and task.get("taskId"),
            "任务顺序或执行标识异常",
        )
        ids.add(task["executionId"])


def validate_rotation(tasks, ids):
    accounts = [t for t in tasks if t["taskId"] == "rotation-account"]
    kinds = [t["taskId"] for t in tasks]
    expected = ["rotation-account"] * len(accounts)
    if kinds[0] == "run-preparation":
        expected.insert(0, "run-preparation")
    if kinds[-1] == "rotation-finish":
        expected.append("rotation-finish")
    require(kinds == expected and 2 <= len(accounts) <= 10, "轮换账号数量或顺序无效")
    runs = set()
    for account in accounts:
        child = account.get("group")
        if child is None:
            require(account["status"] != "success", "轮换缺少分组结果")
            continue
        require(
            isinstance(child, dict)
            and isinstance(child.get("runId"), str)
            and _ID.fullmatch(child["runId"])
            and child["runId"] not in runs
            and isinstance(child.get("taskGroupId"), str)
            and child["taskGroupId"]
            and isinstance(child.get("tasks"), list),
            "轮换分组报告无效",
        )
        runs.add(child["runId"])
        steps = child["tasks"]
        validate_steps(steps, ids)
        if account["status"] == "success":
            require(steps and all(t["status"] == "success" for t in steps), "分组结果矛盾")


def read_report(target, begin, end, group, started, code):
    path = target.location(begin)
    require(path == target.location(end) and end["runId"] == begin["runId"], "运行标识不一致")
    meta = path.stat(follow_symlinks=False)
    require(
        stat.S_ISREG(meta.st_mode)
        and meta.st_nlink == 1
        and meta.st_size <= 4 * 1024 * 1024
        and meta.st_mtime >= started - 1,
        "本轮没有完整新报告",
    )
    report = unpack(path.read_bytes())
    require(
        report.get("runId") == begin["runId"]
        and report.get("status") == end.get("status") in _STATES
        and type(report.get("exitCode")) is int
        and type(end.get("exitCode")) is int
        and report["exitCode"] == code == end["exitCode"]
        and code in (0, 1, 2),
        "进程退出码与当前报告不一致",
    )
    t0 = datetime.fromisoformat(report["startedAt"])
    t1 = datetime.fromisoformat(report["endedAt"])
    require(
        t0.tzinfo
        and t1.tzinfo
        and started - 1 <= t0.timestamp() <= t1.timestamp() <= time.time() + 2,
        "报告时间不在本轮范围内",
    )
    tasks = report.get("tasks")
    require(isinstance(tasks, list), "缺少任务明细")
    require(
        report.get("taskGroupId") == group
        or (not tasks and code == 2 and report.get("taskGroupId") is None),
        "任务组不一致",
    )
    ids = set()
    validate_steps(tasks, ids)
    if group == ROTATION and tasks:
        validate_rotation(tasks, ids)
    require((code == 0) == (report["status"] == "success"), "退出结果矛盾")
    if not code:
        require(
            tasks
            and all(t["status"] == "success" for t in tasks)
            and report.get("cleanupComplete") is True
            and report.get("inputReleased") is True
            and report.get("hasUnconfirmedActions") is False,
            "收尾或输入释放未确认",
        )
    return report


async def run_daily(target, group_key="", *, timeout=7200):
    """独占本机同一安装。取消时请求正常停止，不重跑或杀进程。"""
    if target.executable in _ACTIVE:
        previous = _ACTIVE[target.executable]
        require(previous is not None and previous.returncode is not None, "这一安装已有任务运行")
    _ACTIVE[target.executable] = None
    header = None
    process = None
    announced = asyncio.Event()
    stop_requested = False

    async def execute(group):
        nonlocal header, process
        if stop_requested:
            return
        started = time.time()
        selection = ("--rotation",) if group == ROTATION else ("--task-group-id", group)
        proc = await target.launch("--run-daily", "--unattended", *selection)
        process = proc
        final = None
        rejected = None
        bad = False
        async for line in proc.stdout:
            kind, _, payload = line.partition(b" ")
            if kind not in {b"AZAS_RUN", b"AZAS_RESULT", b"AZAS_ERROR"}:
                continue
            try:
                obj = unpack(payload)
                if kind == b"AZAS_ERROR":
                    require(rejected is None and obj.get("exitCode") == 2, "启动拒绝标记冲突")
                    rejected = obj
                elif kind == b"AZAS_RUN":
                    require(header is None and final is None, "重复启动标记")
                    path = target.location(obj)
                    header = obj
                    announced.set()
                    if path.exists() and path.stat().st_mtime < started - 1:
                        bad = True
                else:
                    require(header is not None and final is None, "错误的结束标记")
                    final = obj
            except (ValueError, ContractError, OSError, TypeError):
                bad = True
        code = await proc.wait()
        if rejected and not header and not final and not bad and code == 2:
            raise ContractError(
                {
                    "elevation_required": "请先以管理员身份运行 AUTO-MAS",
                    "already_running": "助手已运行，请先正常退出已有实例",
                    "configuration_required": "请先在助手中保存任务配置",
                }.get(rejected.get("error"), "助手拒绝启动，请核对运行条件")
            )
        require(
            not bad and header and final and rejected is None,
            "缺少可信的本轮报告，请检查助手版本、权限或已有实例",
        )
        return read_report(target, header, final, group, started, code)

    async def supervise(group):
        try:
            return await execute(group)
        except Exception as error:
            return error
        finally:
            announced.set()

    async def stop(job):
        nonlocal stop_requested
        stop_requested = True
        try:
            async with asyncio.timeout(55):
                await announced.wait()
                if not job.done() and header is not None:
                    answer = await target.request("--stop-run", header["runId"])
                    require(
                        answer.get("runId") == header["runId"] and answer.get("accepted") is True,
                        "停止回执不匹配",
                    )
                result = await asyncio.shield(job)
                return (
                    not isinstance(result, Exception)
                    and result is not None
                    and (result["cleanupComplete"] is True and result["inputReleased"] is True)
                )
        except (TimeoutError, OSError, ValueError, KeyError, TypeError, ContractError):
            return False

    try:
        group = await target.select_group(group_key)
        interrupted = None
        # 两个协程只在本次托管中存活。停止期间仍持续读取助手输出。
        async with asyncio.TaskGroup() as tasks:
            job = tasks.create_task(supervise(group))
            try:
                async with asyncio.timeout(timeout):
                    result = await asyncio.shield(job)
            except (TimeoutError, asyncio.CancelledError) as error:
                interrupted = error
                stopped = await wait_until_settled(tasks.create_task(stop(job)))
                if not stopped:
                    if not job.done():
                        job.cancel()
                    interrupted = ContractError("无法确认助手已停止，请核对本轮收尾，勿直接重跑")
        if interrupted is not None:
            raise interrupted
        if isinstance(result, Exception):
            raise result
        return result
    finally:
        # 正常停止未确认时，保留本机独占，防止另一轮覆盖现场。
        if process is None or process.returncode is not None:
            _ACTIVE.pop(target.executable, None)
        else:
            _ACTIVE[target.executable] = process
