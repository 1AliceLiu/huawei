# cam2761 实时分类视频与帧内 ROI / FINISH

- 时间：2026-12-10 14:45 +08:00。授权：预览 cam2761 的实时分类画面，在视频中展示 ROI 和 finish 线。
- 映射：T2761 → dahua1003293，依据 docs/camera_capacity_mapping.md，实际视频水印 2761。
- 复用 realtime_web.py 和现有 yolo26m_merged12_best_20261021_0957/weights/best.pt，imgsz=960，GPU 0，FP16，sample-fps=5。
- 独立单路预览服务：http://127.0.0.1:8010/；视频：http://127.0.0.1:8011/stream/0。启动前端口查询无监听，启动后两个端口均由 PID 11104 监听；启动器 PID 50668。
- 参数使用 --source rtsp://118.140.234.166:8554/dahua1003293，--calibration-file logs/2026-12-10/cam2761-classified-20261210-144356/calibration.json，--events-db 同目录/events.sqlite3，--host 127.0.0.1；启动环境清空 COUNTS_WEBHOOK_URL，未启用录像。
- ROI 和 FINISH 沿用前次左侧可见道路示意；为运行既有标定校验采用假设方向 [0.2,0.4]→[0.15,0.7]，仅写入本次隔离标定。未确认正式计数车道或通行方向，不作为正式业务标定。
- 结果：直接从 MJPEG 提取的 JPEG 内可见 LGV、Private Car、Motorcycle 类别与置信度，以及 ROI、FINISH 和方向箭头；此次覆盖为视频帧内绘制，独立访问视频地址仍可见。
- 验证：两张不同 SHA256 的 MJPEG 帧；/api/calibration/0 读回几何；原 camera_regions.json SHA256 与启动前一致。Chrome 页面实际加载单路 960×540 图像，截图确认分类及区域线可见。
- 原始证据：logs/2026-12-10/cam2761-classified-20261210-144356/run.json、verification.json、classified-frame.jpg、service.out.log、service.err.log、launcher.pid。
- 无源码改动、无新依赖，未改动原有多路服务或正式标定。树木遮挡仍在；未评测分类或计数准确率，流可能停顿。单路预览另占用一次模型推理与 RTSP 连接。
- 停止：核对 PID 11104 仍为本次 realtime_web.py、端口 8010–8011 和上述文件后停止该进程，必要时处理启动器 50668。原有 8000 服务可继续使用，无正式配置回滚。
