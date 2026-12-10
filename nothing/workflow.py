"""Adapt the workflows from the checked-out main commit to a NothingOSS build."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from nothing.source import build_settings


WORKFLOWS = Path(".github/workflows")
ACTION = Path(".nothing-upstream")
EXPRESSION = re.compile(r"(\$\{\{)(.*?)(\}\})", re.S)
INPUT_DEFAULTS = {"string": "", "boolean": False, "number": 0}
PATCH_START = "提取实际子版本号"
PATCH_END = "配置内核名称"
VENDOR_STEPS = {"添加 一加 骁龙8 Elite/Gen5 处理器支持", "修复 6.6 WiFi/蓝牙兼容性（三星 + 小米）"}
SUKISU_BRANDING = 'bash "$GITHUB_WORKSPACE/scripts/ksu_post_setup.sh" KernelSU sukisu'
SUKISU_REF = '''ksu_ref=$(bash "$PYTHONPATH/nothing/sukisu-ref.sh" KernelSU "$BRANCH" "${{ inputs.enable_susfs }}")
    echo "KSU_BUILD_REF=$ksu_ref" >> "$GITHUB_ENV"
    echo "SukiSU-Nova 上游分支: $ksu_ref"'''


def emit(path, values):
    with open(os.environ[path], "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def read_workflow(path):
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def trigger(workflow, name):
    return workflow.get("on", workflow.get(True))[name]


def rewrite_expression(expression, bindings=False):
    if bindings:
        expression = expression.replace("needs.resolve-version.outputs.", "fromJSON(inputs.source).")
        expression = expression.replace("needs.get-ksu-manager.outputs.", "fromJSON(inputs.manager).")
        return re.sub(r"\binputs\.(?!source\b|manager\b)(\w+)", r"fromJSON(inputs.dispatch).\1", expression)
    expression = expression.replace("secrets.GITHUB_TOKEN", "github.token")
    return re.sub(r"\binputs\.(\w+)", r"fromJSON(steps.nothing_bind.outputs.context).\1", expression)


def rewrite(value, bindings=False):
    if isinstance(value, dict):
        return {key: rewrite(item, bindings) for key, item in value.items()}
    if isinstance(value, list):
        return [rewrite(item, bindings) for item in value]
    if isinstance(value, str):
        return EXPRESSION.sub(lambda m: m[1] + rewrite_expression(m[2], bindings) + m[3], value)
    return value


def convert_step(step):
    step = dict(step)
    if "if" in step and not step["if"].startswith("${{"):
        step["if"] = "${{ " + step["if"] + " }}"
    if "run" in step:
        step.setdefault("shell", "bash")
    return rewrite(step)


def position(steps, name):
    positions = [index for index, step in enumerate(steps) if step.get("name") == name]
    if len(positions) != 1:
        raise ValueError(f"Expected one upstream step named {name!r}, found {len(positions)}")
    return positions[0]


def patch_steps(steps):
    begin, end = position(steps, PATCH_START), position(steps, PATCH_END)
    if begin >= end:
        raise ValueError("Upstream patch steps are out of order")
    result = []
    replaced = 0
    for step in steps[begin:end]:
        if step.get("name") in VENDOR_STEPS:
            continue
        run = step.get("run", "")
        if SUKISU_BRANDING in run:
            replaced += run.count(SUKISU_BRANDING)
            step = dict(step, run=run.replace(SUKISU_BRANDING, SUKISU_REF))
        result.append(convert_step(step))
    if replaced != 1:
        raise ValueError("Review the SukiSU version hook in the main branch build workflow")
    return result


def bind_step(declarations, bindings):
    if extra := bindings.keys() - declarations.keys():
        raise ValueError(f"Unknown inputs forwarded by kernel-custom: {', '.join(sorted(extra))}")
    env = {}
    for name, definition in declarations.items():
        if name in bindings:
            value = bindings[name]
        elif definition.get("required") and "default" not in definition:
            raise ValueError(f"kernel-custom no longer forwards required input {name}")
        else:
            value = definition.get("default", INPUT_DEFAULTS[definition["type"]])
        env[f"NOTHING_INPUT_{name}"] = rewrite(value, bindings=True) if isinstance(value, str) else json.dumps(value)
    return {"id": "nothing_bind", "name": "读取 main 的构建参数", "shell": "bash",
            "env": env, "run": "python3 -m nothing.workflow bind"}


def create_action(mode):
    import yaml

    custom = read_workflow(WORKFLOWS / "kernel-custom.yml")
    custom_job = custom["jobs"]["get-ksu-manager" if mode == "manager" else "build-custom-kernel"]
    workflow_path = Path(custom_job["uses"])
    if workflow_path.parent != WORKFLOWS:
        raise ValueError(f"Unexpected reusable workflow location: {workflow_path}")
    workflow = read_workflow(workflow_path)
    job, = workflow["jobs"].values()
    steps = job["steps"]
    args = {name: {"description": f"JSON {name} for kernel-custom", "required": True}
            for name in ("dispatch", "source", "manager")}
    declarations = trigger(workflow, "workflow_call")["inputs"]
    converted = [bind_step(declarations, custom_job["with"])]
    action = {"name": f"Nothing main {mode}", "description": "Generated from this run's main commit", "inputs": args}
    if mode == "manager":
        converted += [convert_step(step) for step in steps if not step.get("uses", "").startswith("actions/checkout@")]
        action["outputs"] = {name: {"description": name, "value": expression}
                             for name, expression in job["outputs"].items()}
    else:
        converted.extend(convert_step(steps[position(steps, name)]) for name in (
            "构建信息摘要", "清理磁盘空间", "安装编译依赖", "配置 Git", "克隆依赖仓库",
        ))
        converted.extend([
            {"name": "安装 Nothing 编译依赖", "shell": "bash",
             "run": "sudo apt-get install -y bc libncurses-dev libncurses5 libtinfo5 device-tree-compiler zstd gcc-aarch64-linux-gnu gcc-arm-linux-gnueabi"},
            {"name": "拉取固定的 NothingOSS 源码提交", "shell": "bash", "run": "python3 -m nothing.source checkout",
             "env": {"NOTHING_PLAN": "${{ inputs.source }}", "BUILD_INPUTS": "${{ steps.nothing_bind.outputs.context }}"}},
        ])
        converted.extend(patch_steps(steps))
    action["runs"] = {"using": "composite", "steps": converted}
    ACTION.mkdir(exist_ok=True)
    (ACTION / "action.yml").write_text(yaml.safe_dump(action, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (ACTION / "input-types.json").write_text(json.dumps({name: config["type"] for name, config in declarations.items()}),
                                            encoding="utf-8")
    print(f"Loaded {custom_job['uses']} from main with {len(converted)} steps")


def bind_inputs():
    types = json.loads((ACTION / "input-types.json").read_text(encoding="utf-8"))
    context = {}
    for name, kind in types.items():
        value = os.environ[f"NOTHING_INPUT_{name}"]
        if kind == "string":
            context[name] = value
            continue
        # Actions renders missing boolean input properties as an empty string in env.
        parsed = json.loads(value.lower()) if value else INPUT_DEFAULTS[kind]
        if type(parsed) not in ({bool} if kind == "boolean" else {int, float}):
            raise ValueError(f"Expected {kind} value for {name}")
        context[name] = parsed
    emit("GITHUB_OUTPUT", {"context": json.dumps(context, separators=(",", ":"))})


def prepare(mode):
    source = json.loads(os.environ["NOTHING_PLAN"])
    dispatch = json.loads(os.environ["DISPATCH_INPUTS"])
    schema = trigger(read_workflow(WORKFLOWS / "kernel-custom.yml"), "workflow_dispatch")["inputs"]
    settings = build_settings(dispatch)
    forwarding = {name: dispatch[name] if name in dispatch else definition.get("default", "")
                  for name, definition in schema.items()}
    forwarding.update(kernel_version=source["kernel_version"], supp_op=False,
                      version=settings["version_name"], build_time=settings["build_time"])
    for name, definition in schema.items():
        if definition["type"] == "choice" and name in dispatch and forwarding[name] not in definition["options"]:
            raise ValueError(f"main does not accept {name}={forwarding[name]!r}")
    emit("GITHUB_OUTPUT", {"dispatch": json.dumps(forwarding, separators=(",", ":"))})
    if mode == "patches":
        root = Path(os.environ["GITHUB_WORKSPACE"])
        kernel = root / "nothing-kernel"
        env = {"CONFIG": f"{source['android_version']}-{source['kernel_version']}-{source['sub_level']}",
               "KERNEL_ROOT": kernel, "DEFCONFIG": kernel / "common/arch/arm64/configs/gki_defconfig",
               "ZZH_PATCHES": root}
        env.update({name: root / directory for name, directory in (
            ("SUSFS4KSU", "susfs4ksu"), ("KERNEL_PATCHES", "kernel_patches"), ("SUKISU_PATCHES", "SukiSU_patch"),
            ("ANYKERNEL3", "AnyKernel3"), ("ACTION_BUILD", "Action-Build"),
        )})
        emit("GITHUB_ENV", env)
    create_action(mode)


def resolve_main():
    repository = os.environ["GITHUB_SERVER_URL"] + "/" + os.environ["GITHUB_REPOSITORY"]
    sha, ref = subprocess.check_output(["git", "ls-remote", "--exit-code", repository, "refs/heads/main"], text=True).split()
    if ref != "refs/heads/main" or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Unable to resolve main to an immutable commit")
    emit("GITHUB_OUTPUT", {"sha": sha})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["manager", "patches", "bind", "resolve-main"])
    command = parser.parse_args().command
    if command == "bind":
        bind_inputs()
    elif command == "resolve-main":
        resolve_main()
    else:
        prepare(command)


if __name__ == "__main__":
    main()
