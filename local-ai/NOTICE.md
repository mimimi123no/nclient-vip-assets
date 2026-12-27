Qwen2.5-0.5B-Instruct by the Qwen team, Apache 2.0. Source https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/tree/7ae557604adf67be50417f59c2c2f167def9a775

Changes for NClient: BF16 linear and embedding matrices quantized to signed 4-bit groups of 32 with binary16 scales, split into shards for Lua. Vocabulary and merges repacked as byte strings and integer IDs. No upstream endorsement. The separate Lite model is trained from scratch for NClient.
