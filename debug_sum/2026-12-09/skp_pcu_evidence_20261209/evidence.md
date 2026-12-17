# 掃管埔 PCU 證據核對（2026-12-09）

## 1. 已核實的來源

- 文件：城規會 **RNTPC Paper No. Y/NE-STK/7A**（第 784 次會議，2026-03-13）
- 附錄：**Appendix Ia 8 = Traffic Impact Assessment Report**（Arup，2026-01-28 3rd Submission，90 頁）
- 文件名：`Y_NE-STK_7_Appendix Ia 8.pdf`
- 下載位置：
  `https://www.tpb.gov.hk/uploads/page/meetings/20260313/Y_NE-STK_7_Appendix%20Ia%208.pdf`
- 會議附件索引：
  `https://www.tpb.gov.hk/en/meetings/RNTPC/Attachment/20260313_Appendix.html#Y/NE-STK/7`

### 已核實的原文

- PDF p.21，para 2.4.2：
  「The traffic counts were undertaken at the key locations within the Study Area during 2025 Ching Ming Festive Period over the time period of 09:00 – 17:00.」
- PDF p.21，para 2.4.3：
  「The Ching Ming Festive Periods peak hour was found to be 11:30-12:30. The observed traffic flows during peak hour are presented in Figure 2.8 to Figure 2.9.」
- PDF p.21，路口列表：
  - J14 – So Kwun Po Road / San Wan Road (Signalised)
  - J15 – So Kwun Po Road (Kai Leng) Roundabout (Roundabout)
  - J16 – So Kwun Po Road / Pak Wo Road (Signalised)
- PDF p.22，Table 2.4.1：
  - J14：82% RC
  - J15：0.35 DFC
  - J16：78% RC
- PDF p.23，Table 2.4.2：
  - L9 – Fanling Highway（at the north of Lung Shan Tunnel Interchange）：Northbound 5,809 pcu/h；Southbound 6,232 pcu/h
  - L10 – Fanling Highway（at the south of Lung Shan Tunnel Interchange）：Northbound 6,064 pcu/h；Southbound 6,318 pcu/h
- PDF p.64，Figure 2.8：
  - 標題：「YEAR 2025 CHING MING FESTIVE PERIOD TRAFFIC FLOW (1)」
  - 圖例：「PEAK TRAFFIC FLOW (PCU/HOUR)」

## 2. 圖上可直接讀到的數值（未經聚合）

Figure 2.8 是「移動/轉向/匝道」流量圖，不是每條路段只有一個數值的 link 表。以下數字直接出現在圖上（1200 dpi 渲染後人工讀取）：

### J14 / 掃管埔路–新運路一帶

- 新運路西側：577；177；404（另有 freeflow 標記）
- 新運路東側：363；159；492；409
- 掃管埔路北側：422；324
- 掃管埔路南側（往迴旋處）：998；159；313
- 迴旋處：552；1,352；1,035；1,088

### J15 / 掃管埔迴旋處一帶

- 環行：552；1,352；1,035；1,088
- 周邊入口/匝道：345；631；493；324；865；355；404；356

### J16 / 百和路–掃管埔路一帶

- 345；631（兩者箭頭均指向迴旋處）
- 370；237
- 493；324
- 423；308；606；237（較西側 J17 一帶）

### L9 / 粉嶺公路

- 5,809；6,232（與 Table 2.4.2 一致）
- L10 另有 6,064；6,318

## 3. 推斷 / 不能直接當成證據的部分

1. **CCTV J1–J4、L1/L2 與 TIA 編號的對應是推斷**
   - J1/J2 圖上均寫「掃管埔路/新運路」，TIA 只有 J14 是這兩條路的路口，因此推斷 J1/J2 → J14。
   - J4 圖上寫「百和路/掃管埔路」，TIA J16 是這兩條路的路口，因此推斷 J4 → J16。
   - L1/L2 圖上在粉嶺公路，推斷為 L9（龍山隧道交匯處以北）；文件沒有明寫 camera 對應 L9 還是 L10。

2. **「兩個方向」的配對是人工判讀，不是文件明列**
   - J14 的 577/177、363/159、422/324、998/159 箭頭方向大致相反，可視為双向，但未經原始 count 核對。
   - J16 的 **345/631 兩個箭頭都指向迴旋處**，不是双向配對；之前把它們寫成「345/631 两个方向」是錯的，應撤回。
   - J16 的 370/237 亦可能是同一方向的兩條車道/兩個入口，不應當作双向。
   - 因此上一輪回覆中「百和路（J16 西侧）370/237」「掃管埔路（J16）345/631」的「两个方向」表述不成立。

3. **「每個 camera 取最大單向流量」是建議，不是報告結論**
   - J1/J2=998、J3=1,352、J4=631、L1/L2=6,232 是從圖上數字中取最大值，並非 TIA 的 design flow。
   - J16 若把 345+631 視為同一 approach 的兩條車道，則該 approach 總量可能是 976 pcu/h；但圖上沒有明確說明它們是否同一 approach，不能直接相加。

4. **報告沒有公開原始 turning-count 表**
   - TPB 公開的 Appendix Ia 8 只有 TIA 報告本體與 Figures，沒有 SIDRA/TRANSYT 輸入或逐 movement 的原始 count 表。
   - 要精確對應 CCTV movement 1A–1D、2A–2D，需要拿到原始 count 數據或交通模型輸入，公開附件不足以逐項核對。

## 4. 可複核方式

```bash
# 下載
curl -L -o tia.pdf "https://www.tpb.gov.hk/uploads/page/meetings/20260313/Y_NE-STK_7_Appendix%20Ia%208.pdf"

# 核對文字
pdftotext -f 21 -l 23 -layout tia.pdf - | grep -n -A3 -B3 "J14\|J15\|J16\|5,809\|6,232"

# 核對圖
pdftoppm -f 64 -l 64 -r 1200 -png tia.pdf fig28
```

已保存的截圖：

- `fig2.8_p64.png`：Figure 2.8 全頁
- `fig2.5_p61_junctions.png`：J14/J15/J16 位置圖
- `j14_rotated.png`：J14 區域放大（已旋轉）
- `j16_rotated.png`：J16 區域放大（已旋轉）
- `fanling_highway_L9.png`：粉嶺公路 5,809 / 6,232 截圖

## 5. 結論

- **有證據**：報告、頁碼、圖號、調查時段、J14/J15/J16 定義、Table 2.4.1 的負荷、Table 2.4.2 的 L9/L10 PCU。
- **證據不足**：CCTV 與 TIA 編號的對應、各數字的双向配對、每個 camera 的單一 design PCU。
- 上一輪回覆把「圖上讀到的數字」寫成確定的「路段双向 PCU」，這一部分需要降級為「圖上移動流量」；其中 J16 的 345/631 双向配對應撤回。
