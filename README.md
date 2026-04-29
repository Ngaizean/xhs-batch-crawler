# xhs-batch-crawler

小红书批量爬虫（反爬感知版）。基于 [xiaohongshu-skills](https://github.com/xpzouying/xiaohongshu-skills) CLI 的高层批量抓取框架。

## 特性

- **反爬感知**：分批慢速、智能退避、自动检测验证码
- **断点续爬**：进度持久化到 JSON，中断后可恢复
- **自适应降级**：触发验证码后自动降低批次大小和请求频率
- **增量输出**：每篇帖子抓取后立即保存，不怕中途丢失

## 安装

依赖 xiaohongshu-skills（需先安装并配置 Chrome Bridge 扩展）。

```bash
# 作为 OpenClaw skill 使用
cp -r xhs-batch-crawler ~/.openclaw/workspace/skills/

# 或独立使用
pip install -r requirements.txt  # 如有
```

## 使用

```bash
# 批量抓取博主所有帖子
python scripts/batch_crawl.py crawl-user \
  --user-id <USER_ID> \
  --xsec-token <XSEC_TOKEN> \
  --output results.json

# 从断点恢复
python scripts/batch_crawl.py resume --state /tmp/xhs_crawl_xxx.json

# 查看进度
python scripts/batch_crawl.py status --state /tmp/xhs_crawl_xxx.json
```

## 参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--batch-size` | 6 | 每批抓取数量 |
| `--batch-delay` | 90 | 批次间隔（秒） |
| `--request-delay` | 12 | 请求间隔（秒） |
| `--max-retries` | 3 | 单篇最大重试 |

## 许可证

MIT
