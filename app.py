import html
import http.server
import json
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, parse_qs
import psycopg2

VN_TZ = timezone(timedelta(hours=7))

PORT = int(os.environ.get("PORT", "10000"))
DATABASE_URL = os.environ.get("DATABASE_URL", "")


def get_conn():
    if not DATABASE_URL:
        raise RuntimeError("Missing DATABASE_URL environment variable")
    return psycopg2.connect(DATABASE_URL)


def calc_mod10(digits: str) -> str:
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        total += d * (3 if idx % 2 == 0 else 1)
    return str((10 - (total % 10)) % 10)


def format_exp(yymmdd: str) -> str:
    if len(yymmdd) == 6 and yymmdd.isdigit():
        return f"{yymmdd[4:6]}/{yymmdd[2:4]}/20{yymmdd[0:2]}"
    return yymmdd or "31/12/2028"


def _build_box_node(cur, b_id, b_code, b_status, b_created):
    cur.execute(
        """
        SELECT ti.Id, ti.SerialNumber, ti.PartNumber, ti.BatchNumber, ti.Status, ica.AssignedTime
        FROM ItemContainerAssignment ica
        JOIN TrackItem ti ON ica.TrackItemId = ti.Id
        WHERE ica.ContainerId = %s AND ica.RemovedTime = 'Dang trong thung'
        ORDER BY ti.Id ASC;
        """,
        (b_id,),
    )
    cans = []
    for r in cur.fetchall():
        cans.append(
            {
                "pk": r[0],
                "serial": r[1],
                "gtin": r[2] or "",
                "lot": r[3] or "",
                "status": r[4] or "",
                "time": r[5].strftime("%d/%m/%Y %H:%M:%S") if r[5] else "",
            }
        )
    return {
        "pk": b_id,
        "code": b_code,
        "status": b_status or "",
        "time": b_created.strftime("%d/%m/%Y %H:%M:%S") if b_created else "",
        "cans": cans,
    }


def _trace_pallet_node(cur, p_id, p_code, p_status, p_created):
    cur.execute(
        """
        SELECT b.Id, b.ContainerCode, b.Status, b.CreatedAt
        FROM ContainerContainerAssignment cca
        JOIN Container b ON cca.ChildContainerId = b.Id
        WHERE cca.ParentContainerId = %s AND cca.RemovedTime = 'Dang tren pallet'
        ORDER BY b.Id ASC;
        """,
        (p_id,),
    )
    boxes = [_build_box_node(cur, r[0], r[1], r[2], r[3]) for r in cur.fetchall()]
    return {
        "found": True,
        "matched_type": "PALLET",
        "matched_code": p_code,
        "pallet": {
            "pk": p_id,
            "code": p_code,
            "status": p_status or "",
            "time": p_created.strftime("%d/%m/%Y %H:%M:%S") if p_created else "",
        },
        "boxes": boxes,
    }


def build_trace(cur, query_code: str) -> dict:
    q = (query_code or "").strip()
    if not q:
        return {"found": False, "error": "Chưa nhập mã truy xuất"}

    cur.execute(
        """
        SELECT c.Id, c.ContainerCode, ct.TypeCode, ct.TypeName, c.Status, c.CreatedAt
        FROM Container c
        JOIN ContainerType ct ON c.ContainerTypeId = ct.Id
        WHERE LOWER(c.ContainerCode) = LOWER(%s) OR LOWER(c.ContainerCode) LIKE LOWER(%s)
        ORDER BY c.Id DESC LIMIT 1;
        """,
        (q, f"%{q}%"),
    )
    c_row = cur.fetchone()

    if c_row:
        c_id, c_code, type_code, type_name, status, created_at = c_row
        if type_code == "PALLET":
            return _trace_pallet_node(cur, c_id, c_code, status, created_at)
        cur.execute(
            """
            SELECT p.Id, p.ContainerCode, p.Status, p.CreatedAt
            FROM ContainerContainerAssignment cca
            JOIN Container p ON cca.ParentContainerId = p.Id
            WHERE cca.ChildContainerId = %s AND cca.RemovedTime = 'Dang tren pallet'
            ORDER BY cca.Id DESC LIMIT 1;
            """,
            (c_id,),
        )
        p_row = cur.fetchone()
        if p_row:
            res = _trace_pallet_node(cur, p_row[0], p_row[1], p_row[2], p_row[3])
            res["matched_type"] = "BOX"
            res["matched_code"] = c_code
            return res
        box_node = _build_box_node(cur, c_id, c_code, status, created_at)
        return {
            "found": True,
            "matched_type": "BOX",
            "matched_code": c_code,
            "pallet": None,
            "boxes": [box_node],
        }

    cur.execute(
        """
        SELECT Id, SerialNumber, PartNumber, BatchNumber, Status, CreatedAt
        FROM TrackItem
        WHERE LOWER(SerialNumber) = LOWER(%s) OR LOWER(SerialNumber) LIKE LOWER(%s)
        ORDER BY Id DESC LIMIT 1;
        """,
        (q, f"%{q}%"),
    )
    i_row = cur.fetchone()
    if not i_row:
        return {"found": False, "error": f"Không tìm thấy mã '{q}' trong cơ sở dữ liệu"}

    i_id, i_serial, i_gtin, i_lot, i_status, i_created = i_row
    cur.execute(
        """
        SELECT b.Id, b.ContainerCode, b.Status, b.CreatedAt
        FROM ItemContainerAssignment ica
        JOIN Container b ON ica.ContainerId = b.Id
        WHERE ica.TrackItemId = %s AND ica.RemovedTime = 'Dang trong thung'
        ORDER BY ica.Id DESC LIMIT 1;
        """,
        (i_id,),
    )
    b_row = cur.fetchone()
    if b_row:
        cur.execute(
            """
            SELECT p.Id, p.ContainerCode, p.Status, p.CreatedAt
            FROM ContainerContainerAssignment cca
            JOIN Container p ON cca.ParentContainerId = p.Id
            WHERE cca.ChildContainerId = %s AND cca.RemovedTime = 'Dang tren pallet'
            ORDER BY cca.Id DESC LIMIT 1;
            """,
            (b_row[0],),
        )
        p_row = cur.fetchone()
        if p_row:
            res = _trace_pallet_node(cur, p_row[0], p_row[1], p_row[2], p_row[3])
            res["matched_type"] = "CAN"
            res["matched_code"] = i_serial
            return res
        box_node = _build_box_node(cur, b_row[0], b_row[1], b_row[2], b_row[3])
        return {
            "found": True,
            "matched_type": "CAN",
            "matched_code": i_serial,
            "pallet": None,
            "boxes": [box_node],
        }

    return {
        "found": True,
        "matched_type": "CAN",
        "matched_code": i_serial,
        "pallet": None,
        "boxes": [],
        "orphan_can": {
            "pk": i_id,
            "serial": i_serial,
            "gtin": i_gtin or "",
            "lot": i_lot or "",
            "status": i_status or "",
            "time": i_created.strftime("%d/%m/%Y %H:%M:%S") if i_created else "",
        },
    }


def render_home_html() -> str:
    return """<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>Cổng Truy Xuất Nguồn Gốc Sản Phẩm</title>
<meta name="format-detection" content="telephone=no"/>
<style>
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; background: #eef3f9; color: #1d2939; }
  .topbar { background: linear-gradient(135deg, #1b4f9c, #2b6cb0); color: #fff; padding: 20px 16px 26px; text-align: center; }
  .topbar h1 { margin: 0; font-size: 19px; }
  .topbar p { margin: 6px 0 0; font-size: 12.5px; opacity: 0.9; }
  .card { max-width: 440px; margin: -14px auto 20px; background: #fff; border-radius: 16px; padding: 18px; box-shadow: 0 4px 16px rgba(16,40,80,0.08); }
  label { display: block; font-size: 13px; font-weight: 600; color: #334155; margin-bottom: 8px; }
  input { width: 100%; padding: 11px 12px; border: 1px solid #cbd5e1; border-radius: 10px; font-size: 14px; }
  button { width: 100%; margin-top: 10px; padding: 11px; border: none; border-radius: 10px; background: #1b4f9c; color: #fff; font-weight: 700; font-size: 14px; cursor: pointer; }
  .hint { font-size: 12px; color: #64748b; margin-top: 12px; line-height: 1.5; }
</style>
</head>
<body>
  <div class="topbar">
    <h1>Thông tin truy xuất</h1>
    <p>Hệ thống xác thực &amp; truy xuất nguồn gốc sản phẩm</p>
  </div>
  <div class="card">
    <form action="/search" method="get">
      <label for="q">Nhập mã sản phẩm / Thùng / Pallet để tra cứu:</label>
      <input id="q" name="q" placeholder="Ví dụ: LON00001, THUNG-00001, PALLET-00001" required/>
      <button type="submit">Tra cứu ngay</button>
    </form>
    <div class="hint">Hoặc dùng Camera điện thoại quét trực tiếp mã QR in trên bao bì sản phẩm.</div>
  </div>
</body>
</html>"""


def render_mobile_trace_html(ai_type: str, id_val: str, serial: str, lot: str, exp: str) -> str:
    conn = get_conn()
    try:
        cur = conn.cursor()
        trace = build_trace(cur, serial)
    finally:
        conn.close()

    found = trace.get("found", False)
    is_pallet = (ai_type == "00") or ("PALLET" in serial.upper())
    is_box = (not is_pallet) and ("THUNG" in serial.upper() or id_val.startswith("1"))

    if is_pallet:
        stage_title = "Xếp kiện Pallet xuất xưởng"
        unit_label = "Pallet hàng (2 Thùng / 16 Lon)"
        id_label = "Mã kiện vận chuyển"
    elif is_box:
        stage_title = "Đóng gói Thùng carton (8 Lon)"
        unit_label = "Thùng carton tiêu chuẩn"
        id_label = "Mã chủng loại Thùng"
    else:
        stage_title = "Kiểm định chất lượng & Đóng lon"
        unit_label = "Lon sữa tiệt trùng nguyên chất"
        id_label = "Mã chủng loại sản phẩm"

    check_ok = True
    if id_val and id_val.isdigit() and len(id_val) in (14, 18):
        check_ok = calc_mod10(id_val[:-1]) == id_val[-1]
    elif id_val:
        check_ok = False

    qc_badge_cls = "badge-ok"
    qc_badge_txt = "✓ SẢN PHẨM CHÍNH HÃNG"
    scan_time = datetime.now(VN_TZ).strftime("%H:%M - %d/%m/%Y")
    db_pk_str = "Chưa ghi nhận xuất xưởng"
    pack_rows_html = ""

    if not check_ok:
        qc_badge_cls = "badge-ng"
        qc_badge_txt = "✕ CẢNH BÁO: MÃ XÁC THỰC KHÔNG HỢP LỆ"
    elif found:
        qc_badge_txt = "✓ SẢN PHẨM CHÍNH HÃNG - ĐÃ XÁC THỰC"
        pallet = trace.get("pallet")
        boxes = trace.get("boxes") or []
        orphan = trace.get("orphan_can")

        if is_pallet and pallet:
            db_pk_str = f"Container PK = #{pallet['pk']}"
            scan_time = pallet.get("time") or scan_time
            items_html = []
            for b in boxes:
                b_short = re.search(r"(THUNG-\d+)", b["code"])
                b_name = b_short.group(1) if b_short else b["code"]
                items_html.append(
                    f'<div class="chip"><b>📦 {html.escape(b_name)}</b> (PK=#{b["pk"]} • {len(b["cans"])}/8 lon)</div>'
                )
            pack_rows_html = f"""
            <div class="card">
              <div class="sec-title">Danh sách Thùng trên Pallet ({len(boxes)} Thùng)</div>
              {''.join(items_html) or '<div class="muted">Chưa có thùng con</div>'}
            </div>"""
        elif is_box and boxes:
            b = boxes[0]
            db_pk_str = f"Container PK = #{b['pk']}"
            scan_time = b.get("time") or scan_time
            pal_m = re.search(r"PALLET-\d+", pallet["code"]) if pallet else None
            pal_code_short = pal_m.group(0) if pal_m else (pallet["code"] if pallet else "")
            pal_txt = f"Pallet #{pallet['pk']} ({pal_code_short})" if pallet else "Chưa xếp lên Pallet"
            can_chips = []
            for c in b["cans"]:
                c_m = re.search(r"(LON\d+)", c["serial"])
                c_name = c_m.group(1) if c_m else c["serial"]
                can_chips.append(f'<span class="pill">🥫 {html.escape(c_name)} (#{c["pk"]})</span>')
            pack_rows_html = f"""
            <div class="card">
              <div class="sec-title">Phả hệ đóng gói Thùng</div>
              <div class="row"><span class="k">Nằm trên Pallet</span><span class="v">{html.escape(pal_txt)}</span></div>
              <div class="row"><span class="k">Số lượng bên trong</span><span class="v">{len(b['cans'])} / 8 Lon Đạt</span></div>
              <div class="pill-wrap">{''.join(can_chips)}</div>
            </div>"""
        else:
            matched_can = orphan
            parent_box = None
            for b in boxes:
                for c in b["cans"]:
                    if serial.lower() in c["serial"].lower():
                        matched_can = c
                        parent_box = b
                        break
            if matched_can:
                db_pk_str = f"TrackItem PK = #{matched_can['pk']}"
                scan_time = matched_can.get("time") or scan_time
                if not id_val and matched_can.get("gtin"):
                    id_val = matched_can["gtin"]
                if matched_can.get("lot") and not lot:
                    lot = matched_can["lot"]
                if str(matched_can.get("status", "")).lower() == "failed":
                    qc_badge_cls = "badge-ng"
                    qc_badge_txt = "✕ CẢNH BÁO: SẢN PHẨM KHÔNG ĐẠT KIỂM ĐỊNH"
            box_txt = f"Thùng #{parent_box['pk']} (THUNG-{parent_box['pk']:05d})" if parent_box else "Đang chờ đóng thùng"
            pal_txt = f"Pallet #{pallet['pk']} (PALLET-{pallet['pk']:05d})" if pallet else "Chưa xếp Pallet"
            pack_rows_html = f"""
            <div class="card">
              <div class="sec-title">Hành trình đóng gói &amp; phân phối</div>
              <div class="row"><span class="k">Mã hồ sơ lô hàng</span><span class="v">{html.escape(db_pk_str)}</span></div>
              <div class="row"><span class="k">Đóng trong Thùng</span><span class="v">{html.escape(box_txt)}</span></div>
              <div class="row"><span class="k">Xếp trên Pallet</span><span class="v">{html.escape(pal_txt)}</span></div>
            </div>"""
    else:
        qc_badge_cls = "badge-warn"
        qc_badge_txt = "✓ MÃ HỢP LỆ (CHƯA GHI NHẬN XUẤT XƯỞNG)"

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<meta name="format-detection" content="telephone=no"/>
<title>Thông tin truy xuất - {html.escape(serial)}</title>
<style>
  * {{ box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
  body {{ margin: 0; background: #eef3f9; color: #1d2939; padding-bottom: 28px; }}
  .topbar {{ background: linear-gradient(135deg, #1b4f9c, #2b6cb0); color: #fff; padding: 16px 18px 22px; text-align: center; }}
  .topbar h1 {{ margin: 0; font-size: 18px; font-weight: 700; letter-spacing: 0.2px; }}
  .topbar .sub {{ font-size: 12px; opacity: 0.88; margin-top: 4px; }}
  .wrap {{ max-width: 460px; margin: -12px auto 0; padding: 0 12px; }}
  .badge {{ text-align: center; padding: 10px 12px; border-radius: 12px; font-weight: 700; font-size: 13px; margin-bottom: 12px; box-shadow: 0 3px 10px rgba(0,0,0,0.08); }}
  .badge-ok {{ background: #e6f9ed; color: #0c7a3e; border: 1px solid #9ae6b4; }}
  .badge-ng {{ background: #ffe8e8; color: #c53030; border: 1px solid #feb2b2; }}
  .badge-warn {{ background: #fff8e1; color: #9c6500; border: 1px solid #f6d57a; }}
  .card {{ background: #fff; border-radius: 16px; padding: 16px; margin-bottom: 12px; box-shadow: 0 4px 14px rgba(16, 40, 80, 0.07); }}
  .stage-head {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 1px solid #edf2f7; padding-bottom: 10px; margin-bottom: 10px; }}
  .stage-name {{ font-size: 16px; font-weight: 700; color: #1a365d; }}
  .stage-time {{ font-size: 12px; color: #3182ce; font-weight: 600; }}
  .company-sub {{ font-size: 12px; color: #64748b; margin-top: 2px; }}
  .row {{ display: flex; justify-content: space-between; gap: 10px; padding: 8px 0; border-bottom: 1px dashed #edf2f7; font-size: 13.5px; }}
  .row:last-child {{ border-bottom: none; }}
  .k {{ color: #64748b; flex-shrink: 0; }}
  .v {{ color: #0f172a; font-weight: 600; text-align: right; word-break: break-all; }}
  .sec-title {{ font-size: 14px; font-weight: 700; color: #1a365d; margin-bottom: 8px; }}
  .pill-wrap {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }}
  .pill {{ background: #edf7ff; color: #1d4ed8; border: 1px solid #bfdbfe; padding: 4px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; }}
  .chip {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 8px 10px; margin-top: 6px; font-size: 13px; }}
  .footer {{ text-align: center; font-size: 11.5px; color: #64748b; margin-top: 14px; }}
</style>
</head>
<body>
  <div class="topbar">
    <h1>Thông tin truy xuất</h1>
    <div class="sub">Hệ thống xác thực &amp; truy xuất nguồn gốc sản phẩm</div>
  </div>
  <div class="wrap">
    <div class="badge {qc_badge_cls}">{qc_badge_txt}</div>
    <div class="card">
      <div class="stage-head">
        <div>
          <div class="stage-name">{html.escape(stage_title)}</div>
          <div class="company-sub">Công ty Cổ phần Thực phẩm Sữa Việt</div>
        </div>
        <div class="stage-time">{html.escape(scan_time)}</div>
      </div>
      <div class="row"><span class="k">{html.escape(id_label)}</span><span class="v">{html.escape(id_val or '---')}</span></div>
      <div class="row"><span class="k">Mã định danh sản phẩm</span><span class="v">{html.escape(serial)}</span></div>
      <div class="row"><span class="k">Phân loại</span><span class="v">{html.escape(unit_label)}</span></div>
      <div class="row"><span class="k">Số lô sản xuất</span><span class="v">{html.escape(lot or 'LOT2601')}</span></div>
      <div class="row"><span class="k">Hạn sử dụng</span><span class="v">{html.escape(format_exp(exp))}</span></div>
      <div class="row"><span class="k">Nguyên liệu sử dụng</span><span class="v">Sữa hoàn toàn từ sữa bò tươi</span></div>
      <div class="row"><span class="k">Nhà sản xuất</span><span class="v">Nhà máy Chế biến &amp; Đóng gói Sữa</span></div>
      <div class="row"><span class="k">Địa điểm</span><span class="v">TP. Hồ Chí Minh, Việt Nam</span></div>
    </div>
    {pack_rows_html}
    <div class="footer">Phát hành bởi Hệ thống Xác thực &amp; Truy xuất Nguồn gốc Sản phẩm</div>
  </div>
</body>
</html>"""


class CloudTraceHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_html(self, html_str: str, status=200):
        raw = html_str.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path in ("/", ""):
                self._send_html(render_home_html())
                return

            if parsed.path == "/health":
                conn = get_conn()
                cur = conn.cursor()
                cur.execute("SELECT 1;")
                conn.close()
                self._send_json({"ok": True, "service": "gs1-track-trace-cloud"})
                return

            if parsed.path == "/search":
                qs = parse_qs(parsed.query)
                q = qs.get("q", [""])[0].strip()
                if not q:
                    self._send_html(render_home_html())
                    return
                self._send_html(render_mobile_trace_html("01", "", q, "", ""))
                return

            m = re.match(r"^/(01|00)/([^/]+)/21/([^/]+)$", parsed.path)
            if m:
                ai_type, id_val, serial = m.group(1), m.group(2), m.group(3)
                qs = parse_qs(parsed.query)
                lot = qs.get("10", ["LOT2601"])[0]
                exp = qs.get("17", ["281231"])[0]
                self._send_html(render_mobile_trace_html(ai_type, id_val, serial, lot, exp))
                return

            self._send_html(render_home_html(), 404)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, 500)


if __name__ == "__main__":
    print(f"GS1 Cloud Traceability Server listening on 0.0.0.0:{PORT}", flush=True)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), CloudTraceHandler)
    server.serve_forever()
