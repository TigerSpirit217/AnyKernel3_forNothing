# Nothing 设备内核 / AnyKernel3

在 [Actions → Nothing 设备内核 / AnyKernel3](https://github.com/TigerSpirit217/AnyKernel3_forNothing/actions/workflows/nothing-build.yml) 选择 **Run workflow**。默认分支 `nothing` 提供构建入口和机型下拉菜单。

从 `model` 下拉菜单选择手机型号，从 `source_version` 选择官方发布版本。默认实时查询该机型的最新官方发布。历史条目显示机型、OS 版本、发布号和提交短 SHA，构建时固定到该条目的完整提交。历史条目必须与所选机型一致。

需要下拉菜单之外的官方版本时，可以用 `nothing_source` 覆盖选择，例如 `phone-2 Pong-B4.1-260818-1726` 或 `phone-2 sm8475/b/mr`。也可以使用官方 tag 或完整 SHA。

已映射的型号为 `phone-2`、`phone-2a`、`phone-3a`、`phone-3a-pro`、`phone-3`、`phone-3a-lite`、`phone-4a`、`phone-4a-pro`、`phone-4b`、`cmf-phone-1`、`cmf-phone-2-pro`。`common` 内核源码取自 [NothingOSS](https://github.com/NothingOSS) 的指定提交。AOSP 的配套清单、构建工具和产物格式沿用 `main`。

SukiSU-Nova 的内核版本会带上实际集成的上游分支，例如 `@main` 或 `@builtin`。可在构建日志的 `SukiSU version` 行核对。

`main` 跟踪 `LingLuo17/AnyKernel3` 的 `main`。同步上游时选择本仓库的 `main`，也可以用 `gh repo sync TigerSpirit217/AnyKernel3_forNothing --branch main`。每次构建都会固定本仓库当前的 `main` 提交，读取 [`kernel-custom.yml`](https://github.com/TigerSpirit217/AnyKernel3_forNothing/blob/main/.github/workflows/kernel-custom.yml) 的参数，执行同一提交中的管理器与完整构建步骤。`nothing` 分支负责替换 `common` 的源码和修正 SukiSU-Nova 的分支后缀。

Nothing 选源代码迁自 [GKI_Kernels_forNothing](https://github.com/TigerSpirit217/GKI_Kernels_forNothing/tree/dev/nothing)，原许可证见 [nothing/LICENSE](nothing/LICENSE)。
