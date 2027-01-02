<!-- auto-mas:i18n
{
  "display_name_i18n": {"zh_CN":"蔚蓝助手专项","en":"AzurAssistant adapter","ja":"AzurAssistant 連携"},
  "description_i18n": {"zh_CN":"运行蔚蓝助手的一条龙任务组或多账号轮换，查看执行明细。","en":"Run an AzurAssistant daily group or saved account rotation and review task results.","ja":"AzurAssistant のデイリータスクや保存済みのアカウントローテーションを実行し、結果を確認できます。"},
  "tags_i18n": {"zh_CN":["蓝色星原：旅谣","脚本适配"],"en":["Azur Promilia","Script adapter"],"ja":["アズールプロミリア","スクリプト"]}
}
-->

<p align="center">
  <a href="https://azurassistant.com/"><img src="src/auto_mas_azas/auto_mas_icon.png" alt="蔚蓝助手" width="72"></a>
</p>

<h1 align="center">蔚蓝助手专项</h1>

<p align="center">用 AUTO-MAS 手动或定时运行《蓝色星原：旅谣》的一条龙任务。</p>

## 开始前

- 在 Windows x64 上使用支持插件 API 6 的 [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS) 和[蔚蓝助手](https://github.com/1848639272/AzurAssistant/releases) 1.0.12 或更高版本。
- 请在同一 Windows 用户的主桌面上运行托管。默认运行单个任务组。多账号轮换需要蔚蓝助手 1.0.13 或更高版本，仅支持本地国服。

## 第一次托管

1. **保存任务组**　登录游戏，在蔚蓝助手中选好本地或云游戏模式，配置并保存一条龙任务组。随后完全退出助手，包括托盘中的实例。
2. **新建托管**　以管理员身份启动 AUTO-MAS，在「插件中心」启用「蔚蓝助手专项」。进入「托管管理 → 新建托管 → 专项适配」，选择蔚蓝助手。
3. **选择任务组**　将「蔚蓝助手程序目录」设为包含 `AzurAssistant.exe` 的文件夹。插件会读取已保存的任务组，首次选中「默认任务组」，也可以从下拉列表切换。
4. **先手动运行一次**　执行会话选「主桌面」，模式选「自动代理」。建议关闭自动重试，先用一组不消耗体力或材料的短任务试跑，确认执行顺序和结果后再设置定时计划。

## 多账号轮换

在蔚蓝助手中为 2 至 10 个账号选择任务组、排序并保存轮换方案。重新打开托管设置，在「一条龙任务组」中选择「多账号轮换」。AUTO-MAS 只需选择一个托管用户，运行超时覆盖整轮。

每次启动前，助手都会核对最新保存的轮换方案。方案失效时，本轮不会启动。可在 AUTO-MAS 执行历史中查看整轮结果和各账号的任务明细，也可在助手首页的「执行报告」中查看总报告和分组报告。

## 运行与排查

**修改任务组后怎么刷新？**　在助手中新增、改名或删除任务组后，重新打开托管设置。临时切换助手里的当前组不会改变托管选择。删除后重建同名组也需要重新选择。

**如何停止任务？**　可以在 AUTO-MAS 中停止托管，也可以在助手中停止一条龙。运行超时默认 120 分钟，可设为 1 至 1440 分钟。超时后插件会请求助手停止本轮任务。

**在哪里看结果？**　在 AUTO-MAS 的执行历史中查看每项任务的耗时和结果。助手返回的领取份数、消耗和跳过原因也会一并显示。若提示结果未知或未确认停止，请先核对游戏现场和助手日志，避免重复消耗。

## 反馈与开发

<!-- maintainers:start -->
**维护者**　[@1848639272](https://github.com/1848639272)
<!-- maintainers:end -->

欢迎在 [Issues](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-azas/issues) 反馈问题或提出建议。反馈问题时，请附上助手、插件和 AUTO-MAS 的版本及错误提示。

感谢 AUTO-MAS 团队提供插件框架与技术支持。

[更新日志](CHANGELOG.md) · [插件源码](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-azas/tree/main/src) · [运行依赖](pyproject.toml) · [插件许可](LICENSE) · [官方模板](https://github.com/AUTO-MAS-Project/AUTO-MAS-Plugin-Template)与[模板许可](.github/LICENSE)
