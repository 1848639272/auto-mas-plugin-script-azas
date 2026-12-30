"""在已安装 wheel 的宿主环境中验证插件，不调用助手或游戏。"""

import asyncio
import json
import tomllib
from importlib.metadata import distribution
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]


def test_package_and_locales():
    import auto_mas_azas as entry

    spec = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    dist = distribution(spec["name"])
    assert dist.version == spec["version"]
    assert Path(entry.__file__).samefile(dist.locate_file("auto_mas_azas/__init__.py"))
    assert entry.PLUGIN_API_VERSION == "6"
    assert entry.PLUGIN.script_type_key == "AzurAssistant"
    assert {k.strip() for k in dist.metadata["Keywords"].split(",")} == {
        "auto-mas-plugin",
        "auto-mas-id:azas_adapter",
    }
    assert set(map(Requirement, dist.requires or [])) == set(map(Requirement, spec["dependencies"]))
    package = files(entry)
    assert package.joinpath("auto_mas_icon.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    locales = [
        json.loads(package.joinpath("i18n", lang + ".json").read_text("utf-8"))
        for lang in ("zh_CN", "en", "ja")
    ]
    assert locales[0].keys() == locales[1].keys() == locales[2].keys()
    assert "plugins.azas_adapter.script.config.info.task_group.label" in locales[0]
    assert all(text.strip() for lang in locales for text in lang.values())


def test_default_and_custom_options(tmp_path):
    from auto_mas_azas.plugin import DEFAULT_GROUP, AzasPlugin, AzasScript, Target

    target = Target(tmp_path / "AzurAssistant.exe", tmp_path.resolve())
    key = "a" * 32
    config = {
        "ActiveTaskGroup": "短任务",
        "ActiveTaskGroupId": key,
        "InactiveTaskGroups": [{"Id": "b" * 32, "Name": DEFAULT_GROUP}],
    }
    (tmp_path / "settings.json").write_text(json.dumps(config), "utf-8")
    assert AzasScript.Settings.model_fields["task_group"].default == DEFAULT_GROUP
    request = SimpleNamespace(query_params={"folder": str(tmp_path), "locale": "zh_CN"})
    with patch.object(Target, "installed", return_value=target):
        result = asyncio.run(AzasPlugin.task_groups(None, request))
    assert [(item.value, item.label) for item in result.data] == [
        (DEFAULT_GROUP, DEFAULT_GROUP),
        (key, "短任务"),
    ]


def test_select_by_id_and_reject_recreated_group(tmp_path):
    from auto_mas_azas.runtime import DEFAULT_GROUP, ContractError, Target

    target = Target(tmp_path / "AzurAssistant.exe", tmp_path)
    default = {"id": "a" * 32, "name": DEFAULT_GROUP, "isDefault": True}
    chosen = {"id": "b" * 32, "name": "短任务", "isDefault": False}
    with patch.object(Target, "request", new_callable=AsyncMock) as query:
        query.return_value = {"groups": [chosen, default]}
        assert asyncio.run(target.select_group(DEFAULT_GROUP)) == default["id"]
        query.assert_awaited_once_with("--list-task-groups")
        chosen["name"] = "改名任务"
        assert asyncio.run(target.select_group(chosen["id"])) == chosen["id"]
        query.return_value = {"groups": [default, {**chosen, "id": "c" * 32}]}
        with pytest.raises(ContractError, match="重新选择"):
            asyncio.run(target.select_group(chosen["id"]))


def test_current_settings_take_priority_over_legacy_group():
    from auto_mas_azas.plugin import migrate_selection

    config = {
        "info": {"task_group": "a" * 32},
        "users": {"data": {"one": {"selection": {"task_group": "b" * 32}}}},
    }
    assert migrate_selection(config)["info"]["task_group"] == "a" * 32


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"status": "success", "detail": {"skipped": True}}, "按条件跳过"),
        ({"status": "skipped", "reasonCode": "recovered_after_failure"}, "失败后已恢复"),
        (
            {"status": "cancelled", "detail": {"text": "已领取 1 份"}},
            "已取消 · 1.5 秒 · 已领取 1 份",
        ),
    ],
)
def test_report_summary(fields, expected):
    from auto_mas_azas.plugin import task_summary

    assert expected in task_summary({"order": 1, "name": "委托", "durationMs": 1500, **fields})
