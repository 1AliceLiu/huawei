# 模型文件

服务器本目录保留当前生产的 `best_b10.engine`、`classes.json` 和原始 `best.pt`，不进入 Git 或镜像构建上下文。哈希及来源见 `manifest.json`。

现有 engine 对应 NVIDIA L20、当前固定 DeepStream 9/TensorRT 运行环境，输入 640、最大 batch 10。更换 GPU/TensorRT 时需从原始权重重新导出并验证，不能承诺 engine 跨设备通用。仅删除项目相关 /opt 目录不需要重新导出。
