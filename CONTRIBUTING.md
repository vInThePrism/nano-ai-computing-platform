# 开发约定

完整理由见 [ADR-0001](docs/adr/0001-git-workflow.md)。

## 分支与 PR

1. 从最新的 `main` 拉分支：`git switch -c feat/<短描述> origin/main`
2. 小步提交，提交信息遵循 Conventional Commits：`<type>(<scope>): <描述>`
   - type：`feat` `fix` `test` `docs` `refactor` `perf` `ci` `build` `chore`
3. 推送并开 PR，按模板填写；CI 通过后以 **merge commit** 方式合并，合并后删除分支。

## 回滚一个功能

```bash
git log --first-parent --oneline main      # 找到该功能的合并提交
git revert -m 1 <merge-sha>                # 生成一个反向提交
```

## 本地检查

```bash
make lint test   # 与 CI 跑的内容一致
```
