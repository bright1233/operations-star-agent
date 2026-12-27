# Available API Models

Retrieved from `https://token.sensenova.cn/v1/models` (2026-07-01).

## Model List

| Model ID | Type | Input | Output | Context | Max Output | Description |
|----------|------|-------|--------|---------|------------|-------------|
| `sensenova-6.7-flash-lite` | Multimodal | text + image | text | 262K | 65K | Lightweight multimodal agent model for real-world workflows |
| `deepseek-v4-flash` | Conversational | text | text | 1M | 65K | High-performance conversational model, supports thinking/non-thinking modes, tool calling |
| `glm-5.2` | Long-horizon | text | text | 1M | 131K | Flagship model for long-horizon tasks, project-level engineering contexts |
| `sensenova-u1-fast` | Infographic generation | text | image | 262K | 65K | Accelerated version based on SenseNova U1, specialized for infographics |

## Common Properties
- All models are **free** (pricing: 0)
- All support: `tools`, `json_mode`, `reasoning`
- All support sampling parameters: `temperature`, `stop`
- All hosted in China (CN)

## Current Config Usage
- `replyModel`: `deepseek-v4-flash`
- `visionModel`: `sensenova-6.7-flash-lite`
- `tweetCopyModel`: `deepseek-v4-flash`

## Notes
- `sensenova-6.7-flash-lite` is the only vision-capable model (supports image input)
- `deepseek-v4-flash` has the largest context window (1M) among text-only models
- `glm-5.2` has the largest max output (131K) - useful for long-form generation
- `sensenova-u1-fast` outputs images, not text - not suitable for reply generation