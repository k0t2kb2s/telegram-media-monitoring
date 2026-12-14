import argparse
import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .aggregate import build
from .common import ROOT, settings
from .store import connect


DASHBOARD_DIR = ROOT / "dashboard"


def load_analysis(path=None):
    conn = connect(path)
    try:
        return build(conn, settings())
    finally:
        conn.close()


def load_review_queue(limit=200, path=None):
    conn = connect(path)
    try:
        rows = conn.execute(
            """SELECT l.channel,l.msg_id,l.valid,l.review_status,
                      l.classification_confidence,l.review_reasons,
                      l.validation_errors,l.promotion_label,
                      l.promotion_subject_raw,l.promotion_reason,
                      l.promotion_evidence_quote,l.promotion_confidence,
                      l.promotion_signals,p.text
               FROM labels l JOIN posts p
                 ON p.channel=l.channel AND p.msg_id=l.msg_id
               WHERE l.valid=0 OR l.review_status='pending'
               ORDER BY l.labeled_at DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [
            {
                **dict(row),
                "link": f"https://t.me/{row['channel']}/{row['msg_id']}",
                "review_reasons": json.loads(row["review_reasons"] or "[]"),
                "validation_errors": json.loads(row["validation_errors"] or "[]"),
                "promotion_signals": json.loads(row["promotion_signals"] or "[]"),
            }
            for row in rows
        ]
    finally:
        conn.close()


def load_promotions(limit=500, path=None):
    conn = connect(path)
    try:
        rows = conn.execute(
            """SELECT l.channel,l.msg_id,l.promotion_label,l.promotion_subject_raw,
                      l.promotion_reason,l.promotion_evidence_quote,
                      l.promotion_confidence,l.promotion_signals,l.review_status,
                      l.valid,p.date,p.text
               FROM labels l JOIN posts p
                 ON p.channel=l.channel AND p.msg_id=l.msg_id
               WHERE l.valid=1 AND l.promotion_label IN
                 ('explicit_ad','likely_promotional','possible_promotional')
               ORDER BY l.promotion_confidence DESC,l.labeled_at DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [
            {
                **dict(row),
                "link": f"https://t.me/{row['channel']}/{row['msg_id']}",
                "promotion_signals": json.loads(row["promotion_signals"] or "[]"),
            }
            for row in rows
        ]
    finally:
        conn.close()


def load_criticism_events(limit=500, path=None):
    conn = connect(path)
    try:
        rows = conn.execute(
            """SELECT e.*,l.review_status,l.valid,p.text
               FROM criticism_events e
               JOIN labels l ON l.channel=e.channel AND l.msg_id=e.msg_id
               JOIN posts p ON p.channel=e.channel AND p.msg_id=e.msg_id
               ORDER BY l.labeled_at DESC,e.event_index
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [
            {
                **dict(row),
                "link": f"https://t.me/{row['channel']}/{row['msg_id']}",
                "techniques": json.loads(row["techniques"] or "[]"),
            }
            for row in rows
        ]
    finally:
        conn.close()


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DASHBOARD_DIR), **kwargs)

    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/analysis":
            self.send_json(load_analysis())
            return
        if path == "/api/review":
            self.send_json(load_review_queue())
            return
        if path == "/api/events":
            self.send_json(load_criticism_events())
            return
        if path == "/api/promotions":
            self.send_json(load_promotions())
            return
        if path == "/api/health":
            self.send_json({"status": "ok"})
            return
        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, message, *args):
        print(f"{self.client_address[0]} - {message % args}")


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    return parser.parse_args()


def main():
    args = parse_args()
    if not DASHBOARD_DIR.joinpath("index.html").exists():
        raise SystemExit("dashboard/index.html не найден")
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"дашборд: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
