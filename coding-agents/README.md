# Coding Agent Skills

这组 Skills 用于可靠地编排、约束和验收编码智能体。重点不是替代智能体自身能力，而是建立清晰的任务范围、权限边界、真实进度证据、失败恢复和独立验收流程。

## 包含内容

- [auto-pi](./auto-pi/)：按任务类型选模型派发 Pi Coding Agent 任务，失败换模型，中断后可续接原会话，最后独立验收。

## 安装

将对应仓库链接交给支持安装 Skills 的智能体。例如：

```text
帮我安装这个 Skill：https://github.com/CodFrm/skills/tree/main/coding-agents/auto-pi
```

auto-pi 的模型名册不在仓库里：把 `auto-pi/models.example.json` 复制成 `~/.config/auto-pi/models.json`，换成自己的模型（`pi --list-models` 能看到的 `provider/id`）。

本机开发用软链接安装，改完直接生效。auto-pi 的文档和命令用的是 `~/.agents/skills/auto-pi`，两条链接都要建：

```bash
# 在仓库根目录执行
mkdir -p ~/.agents/skills ~/.claude/skills
ln -sfn "$PWD/coding-agents/auto-pi" ~/.agents/skills/auto-pi
ln -sfn "$PWD/coding-agents/auto-pi" ~/.claude/skills/auto-pi
```

链接指向工作区：切到没有 `auto-pi` 的分支，这个 Skill 就失效了。

## 使用边界

- Coding Agent 是受控执行器，不是最终结果裁判。
- 默认不允许提交、推送、发布、部署、删除、修改系统配置或访问凭据。
- 长任务进度必须来自日志、工具调用、文件变更或测试状态等真实证据。
- Agent 报告完成后仍需检查 diff，并独立执行最小相关测试。
