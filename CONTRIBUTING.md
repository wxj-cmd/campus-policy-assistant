# 贡献指南

## 开发环境

```bash
python -m pip install -r requirements-dev.txt
cd frontend && npm install && cd ..
cp .env.example .env
```

## 提交前检查

```bash
python -m compileall -q backend
python -m pytest -q tests
cd frontend && npm run build
```

## 代码约定

- 后端新增配置必须写入 `config.py` 与 `.env.example`，不得在业务代码里硬编码密钥或路径。
- 新增 Agent 工具需在 `backend/services/tools.py` 定义 Pydantic 参数模型与 async 实现，并注意角色绑定在 `build_tools` 闭包内。
- 任何改变检索或回答的逻辑都要补充测试用例，并考虑缓存清理与审计记录。
- 不要提交 `.env`、`zsk/` 原始文档、数据库文件或向量索引。

## 提交信息

推荐使用 `type(scope): description`，例如：

```text
fix(auth): 禁止注册接口传入角色
feat(agent): 增加政策对比工具
docs: 更新部署说明
```
