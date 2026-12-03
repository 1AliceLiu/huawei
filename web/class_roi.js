'use strict';

const cameraIndex = location.pathname.split('/').pop();
const endpoint = `/api/class-roi/${cameraIndex}`;
const calibrationUrl = `/api/calibration/${cameraIndex}`;
const frameUrl = `/calibration-frame/${cameraIndex}`;
const canvas = document.getElementById('canvas');
const ctx = canvas.getContext('2d');
const status = document.getElementById('status');
const saveButton = document.getElementById('save');

let base = null;
let points = [];
let closed = false;
let background = null;
let warm = null;
let history = [];
let baseline = '[]';
let loaded = false;
let saving = false;

function message(text, error = false) {
  status.textContent = text;
  status.dataset.error = String(error);
}

function remember() {
  history.push(JSON.stringify(points));
}

function update() {
  document.getElementById('close-roi').disabled = !loaded || saving || closed || points.length < 3;
  document.getElementById('undo').disabled = !loaded || saving || !history.length;
  document.getElementById('clear').disabled = !loaded || saving || !points.length;
  saveButton.disabled = !loaded || saving || (points.length > 0 && !closed);
  document.getElementById('saved-state').textContent =
    JSON.stringify(points) === baseline ? '当前分类 ROI 已与保存内容同步' : '有未保存的修改';
  draw();
}

function drawPath(path, color, close, label) {
  if (!path.length) return;
  const scale = canvas.width / Math.max(canvas.getBoundingClientRect().width, 1);
  ctx.beginPath();
  path.forEach(([x, y], i) => ctx[i ? 'lineTo' : 'moveTo'](x * canvas.width, y * canvas.height));
  if (close) {
    ctx.closePath();
    ctx.fillStyle = color + '22';
    ctx.fill();
  }
  ctx.strokeStyle = color;
  ctx.lineWidth = 2.5 * scale;
  ctx.stroke();
  path.forEach(([x, y], i) => {
    ctx.beginPath();
    ctx.arc(x * canvas.width, y * canvas.height, 4 * scale, 0, 2 * Math.PI);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.font = `bold ${13 * scale}px system-ui`;
    ctx.fillText(`${label}${i + 1}`, x * canvas.width + 7 * scale, y * canvas.height - 7 * scale);
  });
}

function draw() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (background) ctx.drawImage(background, 0, 0, canvas.width, canvas.height);
  if (base) {
    drawPath(base.roi, '#6ee7b7', true, 'ROI');
    drawPath(base.line, '#fbbf24', false, 'L');
    drawPath(base.direction, '#67e8f9', false, 'D');
  }
  drawPath(points, '#f472b6', closed, 'C');
}

function closeROI() {
  if (!loaded || saving || closed || points.length < 3) return;
  closed = true;
  message('分类 ROI 已闭合，可以保存。');
  update();
}

function setBackground(image) {
  background = image;
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
}

canvas.addEventListener('pointerdown', event => {
  if (!loaded || saving || event.button !== 0) return;
  const rect = canvas.getBoundingClientRect();
  const point = [Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
                 Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))];
  if (closed) {
    remember();
    points = [];
    closed = false;
  }
  if (points.length >= 3) {
    const first = points[0];
    if (Math.hypot((point[0] - first[0]) * rect.width, (point[1] - first[1]) * rect.height) < 10) {
      closeROI();
      return;
    }
  }
  if (points.length >= 64) {
    message('分类 ROI 最多允许 64 个点，请闭合或撤销。', true);
    return;
  }
  remember();
  points.push(point);
  message(`已添加第 ${points.length} 个点；至少 3 个点后点“完成区域”。`);
  update();
});

document.getElementById('close-roi').addEventListener('click', closeROI);
document.getElementById('undo').addEventListener('click', () => {
  if (!loaded || saving || !history.length) return;
  points = JSON.parse(history.pop());
  closed = false;
  message('已撤销上一步。');
  update();
});
document.getElementById('clear').addEventListener('click', () => {
  if (!loaded || saving) return;
  remember();
  points = [];
  closed = false;
  message('已清空；保存后会移除分类 ROI，回退到全部 ROI 观测。');
  update();
});

async function snapshot() {
  let lastError = null;
  for (let attempt = 0; attempt < 5; attempt++) {
    const response = await fetch(frameUrl, {cache: 'no-store'});
    if (response.ok) {
      const url = URL.createObjectURL(await response.blob());
      try {
        const image = new Image();
        image.src = url;
        await image.decode();
        return image;
      } finally {
        URL.revokeObjectURL(url);
      }
    }
    lastError = new Error('尚无有效视频帧，请确认视频已连接后重试。');
    await new Promise(resolve => setTimeout(resolve, 400));
  }
  throw lastError;
}

saveButton.addEventListener('click', async () => {
  if (!loaded || saving) return;
  if (points.length && !closed) {
    message('请先点“完成区域”闭合分类 ROI。', true);
    return;
  }
  saving = true;
  update();
  try {
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({class_roi: points}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '保存失败');
    baseline = JSON.stringify(points);
    base.class_roi = points.map(point => [...point]);
    message('分类 ROI 已保存。shadow 会重载标定并重置跟踪；生产标定未改动。');
  } catch (error) {
    message(error.message, true);
  } finally {
    saving = false;
    update();
  }
});

window.addEventListener('resize', draw);

async function load() {
  try {
    const response = await fetch(calibrationUrl, {cache: 'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '无法加载标定');
    base = data.calibration;
    if (!base || !base.roi) throw new Error('该摄像头还没有计数标定，请先完成区域标定。');
    document.getElementById('title').textContent = `${data.camera} · 分类 ROI`;
    // Keep one preview viewer open so the worker produces a raw frame for the frozen calibration background.
    warm = new Image();
    warm.src = `/stream/${cameraIndex}`;
    await new Promise(resolve => setTimeout(resolve, 700));
    setBackground(await snapshot());
    points = (base.class_roi || []).map(point => [...point]);
    closed = points.length >= 3;
    baseline = JSON.stringify(points);
    history = [];
    loaded = true;
    message(points.length ? '已加载已保存的分类 ROI；点击画面可重新绘制。' : '尚未设置分类 ROI。点击画面开始绘制。');
  } catch (error) {
    message(error.message, true);
  }
  update();
}

load();
