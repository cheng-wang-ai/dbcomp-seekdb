# 给参赛者的理解与验证题

## 这部分实际评什么

官方没有另发一套独立的40分笔试题。这40分来自对真实开发学习记录的评价，且必须先通过数据库全部正式功能用例才有计分资格。

官方题目与评分要求见同目录 `COMPETITION_BRIEF.zh.md` 第3.4节。五个评价维度是：问题理解与自主拆解、技术理解与迁移、独立验证与质疑、实验与反馈迭代、取舍与反思。仅让Agent实现、粘贴Agent解释或记录“测试通过”，不能直接证明参赛者本人的理解。

下面三题是监督Agent根据本题要求设计的学习练习，不是组织方额外发布的试卷，不保证做完即可取得40分。请先独立写预测和理由，再核对实际执行结果；不确定也可以如实写。代码与测试执行由DSH完成。不要把计划写成已执行的结果。

## 第一题：失败语句、事务与强杀恢复（建议先做）

每个场景都从空数据目录开始，执行以下共同前缀：

```sql
CREATE TABLE docs (id BIGINT PRIMARY KEY, tag VARCHAR(8), embedding VECTOR(2));
INSERT INTO docs VALUES (1, 'base', '[0,0]');
BEGIN;
INSERT INTO docs VALUES (2, 'new', '[1,0]');
INSERT INTO docs VALUES (3, 'batch', '[2,0]'), (1, 'dup', '[9,9]');
UPDATE docs SET embedding = '[3,4]' WHERE id = 2;
```

请用自己的话完成：

1. 逐条预测成功或失败；发生失败时，哪些较早修改仍然可见？说明理由。
2. 在事务结束前，预测以下两个查询的完整结果：

   ```sql
   SELECT id, tag FROM docs ORDER BY id;
   SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance
   FROM docs ORDER BY distance LIMIT 5;
   ```

3. 分别预测这四个独立场景重启后的状态：
   - 执行ROLLBACK，再正常关闭并重启。
   - 执行COMMIT并收到成功响应，再SIGKILL并重启。
   - 尚未发送COMMIT，就SIGKILL并重启。
   - 已发送COMMIT，但尚未收到响应就SIGKILL并重启：哪些状态允许出现，哪些状态绝不允许出现？
4. 设计一个能发现“失败的多行INSERT留下部分记录”的检查；写出要检查的结果或不变量。
5. 收到实际测试结果后，再解释结果是否符合预测，以及还需要哪一个不同场景来检验你的解释。

同一条问题、修正和复测链属于同一个证据实例，不能把以上步骤拆开重复计分。

## 第二题：过滤顺序与向量距离并列

从空目录创建并写入：

```sql
CREATE TABLE items (id BIGINT PRIMARY KEY, grp VARCHAR(8), embedding VECTOR(2));
INSERT INTO items VALUES
  (10, 'group_a', '[0,2]'),
  (7, 'group_a', '[0,-2]'),
  (1, 'group_b', '[0,0]'),
  (3, 'group_b', '[0.1,0]');
```

需要预测的查询：

```sql
SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance
FROM items WHERE grp = 'group_a' ORDER BY distance LIMIT 1;
```

请独立给出返回ID和距离，并解释：先对全表取Top1再过滤，会产生什么结果？再自行设计一组不同数据或一次修改/回滚操作，检验你的判断。实际验证完成后，再解释结果与局限。

## 第三题：数据大于内存时如何验证存储方案

假设数据文件为1GiB，而数据库容器的内存预算为256MiB，查询只返回10条记录。

请提出自己的验证方案，包含：

- 需要生成怎样的数据和操作序列？
- 准备测量哪些实际指标，以及为何这些指标能支持或推翻你的预测？
- 怎样安排启动、查询、重启和一次事务操作？
- 你的方案可能漏掉什么情况，如何补一个反例？

不用先写代码；把明确的预测、验证步骤和判断标准发回聊天，DSH会据此执行。看到真实结果之后，再由你解释、调整和复测。

## 回复方式

先选第一题即可，按这个格式写：

```text
我的预测：
我的理由：
我最担心的反例：
我想怎样验证：
```

这不是标准答案模板。请保留你自己的判断和不确定之处。监督Agent只会将你的真实发言、实际执行结果和后续反馈按来源记录，不会代写学生贡献。
