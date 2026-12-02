# -*- coding: utf-8 -*-
"""
Веб-сервер игры «Философия религии: Совет и Софисты (Мафия)».
Нулевые внешние зависимости (только стандартная библиотека Python 3.12).
Поддерживает SSE (реальное время), локальную сеть Wi-Fi и деплой в облако (Render / Railway / VPS).
"""

import json
import mimetypes
import os
import queue
import socket
import sys
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import questions as qbank
from game_engine import GameEngine

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

engine = GameEngine()
ADMIN_TOKENS = set()


def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


class GameHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Quiet clean logging
        if os.environ.get("DEBUG_HTTP"):
            super().log_message(format, *args)

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filepath):
        if not os.path.isfile(filepath):
            self.send_error(404, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(filepath)
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(filepath, "rb") as f:
            content = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0 or length > 2_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def _get_admin_token(self, query_params=None):
        hdr = self.headers.get("X-Admin-Token")
        if hdr:
            return hdr.strip()
        if query_params and "admin_token" in query_params:
            return query_params["admin_token"][0]
        return ""

    def _is_admin(self, query_params=None):
        tok = self._get_admin_token(query_params)
        return bool(tok and tok in ADMIN_TOKENS)

    # ------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # Static assets
        if path.startswith("/static/"):
            rel = path[len("/static/"):].lstrip("/")
            full = os.path.normpath(os.path.join(STATIC_DIR, rel))
            if not full.startswith(os.path.normpath(STATIC_DIR)):
                self.send_error(403)
                return
            self._send_file(full)
            return

        # SPA routes
        if path == "/" or path == "/admin" or path.startswith("/join/"):
            self._send_file(os.path.join(STATIC_DIR, "index.html"))
            return

        # Public info
        if path == "/api/info":
            port = self.server.server_address[1]
            self._send_json({
                "room_title": engine.room_title,
                "phase": engine.phase,
                "lan_ip": get_lan_ip(),
                "port": port,
                "topics": qbank.TOPICS,
            })
            return

        # SSE Stream
        if path == "/api/stream":
            role = qs.get("role", ["player"])[0]
            token = qs.get("token", [""])[0]

            if role == "admin":
                if token not in ADMIN_TOKENS:
                    self._send_json({"error": "Не авторизован как администратор"}, status=401)
                    return
                pid = None
            else:
                p = engine.get_player_by_token(token)
                if not p:
                    self._send_json({"error": "Сессия студента не найдена"}, status=401)
                    return
                pid = p["id"]

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            sub_id, q = engine.subscribe(role=role, pid=pid)
            try:
                while True:
                    try:
                        item = q.get(timeout=15)
                        payload = json.dumps(item["data"], ensure_ascii=False)
                        msg = f"event: {item['event']}\ndata: {payload}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                engine.unsubscribe(sub_id)
            return

        # Admin state polling fallback
        if path == "/api/admin/state":
            if not self._is_admin(qs):
                self._send_json({"error": "Требуется авторизация администратора"}, status=401)
                return
            self._send_json(engine.get_admin_state())
            return

        # Admin question bank
        if path == "/api/admin/questions":
            if not self._is_admin(qs):
                self._send_json({"error": "Требуется авторизация администратора"}, status=401)
                return
            self._send_json({
                "topics": qbank.TOPICS,
                "questions": qbank.get_all_questions(),
            })
            return

        # Admin CSV export
        if path == "/api/admin/export.csv":
            if not self._is_admin(qs):
                self.send_error(401, "Unauthorized")
                return
            csv_data = engine.export_csv().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="philosophy_mafia_{engine.room_code}.csv"')
            self.send_header("Content-Length", str(len(csv_data)))
            self.end_headers()
            self.wfile.write(csv_data)
            return

        self.send_error(404, "Not Found")

    # ------------------------------------------------------------------
    # POST
    # ------------------------------------------------------------------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        body = self._read_json_body()

        # Student join
        if path == "/api/join":
            res, err = engine.join_player(
                name=body.get("name"),
                group=body.get("group"),
                room_code=body.get("room_code"),
                existing_token=body.get("token"),
            )
            if err:
                self._send_json({"ok": False, "error": err}, status=400)
                return
            state = engine.get_player_state(res["player_id"])
            self._send_json({"ok": True, "player_id": res["player_id"], "token": res["token"], "state": state})
            return

        # Student trial answer
        if path == "/api/trial/answer":
            ok, msg = engine.submit_trial_answer(body.get("token"), body.get("option_idx"))
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        # Student night action
        if path == "/api/night/action":
            ok, msg = engine.submit_night_action(body.get("token"), body.get("target_pid"))
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        # Student day vote
        if path == "/api/day/vote":
            ok, msg = engine.submit_day_vote(body.get("token"), body.get("target_pid"))
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        # Student chat
        if path == "/api/chat":
            ok, msg = engine.send_chat(body.get("token"), body.get("text"), body.get("channel", "day"))
            self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
            return

        # Anti-cheat event (supports fetch AND navigator.sendBeacon)
        if path == "/api/anticheat":
            ok = engine.record_anticheat_event(
                token=body.get("token"),
                event_type=body.get("type"),
                detail=body.get("detail", ""),
            )
            self._send_json({"ok": ok})
            return

        # Admin Auth
        if path == "/api/admin/auth":
            pin = str(body.get("pin", "")).strip()
            if pin != str(engine.admin_pin):
                self._send_json({"ok": False, "error": "Неверный PIN-код администратора."}, status=403)
                return
            tok = uuid.uuid4().hex
            ADMIN_TOKENS.add(tok)
            port = self.server.server_address[1]
            self._send_json({
                "ok": True,
                "admin_token": tok,
                "lan_ip": get_lan_ip(),
                "port": port,
                "state": engine.get_admin_state(),
            })
            return

        # Protected Admin routes
        if path.startswith("/api/admin/"):
            if not self._is_admin(qs):
                self._send_json({"ok": False, "error": "Нет прав администратора."}, status=401)
                return

            if path == "/api/admin/start":
                ok, msg = engine.start_game()
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if path == "/api/admin/next":
                ok, msg = engine.next_phase()
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if path == "/api/admin/jump":
                ok, msg = engine.jump_to_phase(body.get("phase"))
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if path == "/api/admin/reset":
                engine.reset_to_lobby()
                self._send_json({"ok": True, "message": "Комната сброшена в Лобби."})
                return

            if path == "/api/admin/action":
                ok, msg = engine.admin_action(body.get("action"), body)
                self._send_json({"ok": ok, "message": msg}, status=200 if ok else 400)
                return

            if path == "/api/admin/questions":
                topic_id = body.get("topic_id")
                question = body.get("question", "").strip()
                options = body.get("options") or []
                correct = body.get("correct", 0)
                explanation = body.get("explanation", "")
                if not question or len(options) < 2:
                    self._send_json({"ok": False, "error": "Заполните вопрос и минимум 2 варианта ответа."}, status=400)
                    return
                item = qbank.add_custom_question(topic_id, question, options, correct, explanation)
                engine.broadcast_state()
                self._send_json({"ok": True, "question": item})
                return

            if path == "/api/admin/questions/delete":
                qid = body.get("id")
                deleted = qbank.delete_custom_question(qid)
                engine.broadcast_state()
                self._send_json({"ok": deleted})
                return

        self.send_error(404, "Not Found")


def run_server(host="0.0.0.0", port=None):
    if port is None:
        port = int(os.environ.get("PORT", 8080))
    server = GameHTTPServer((host, port), RequestHandler)
    lan_ip = get_lan_ip()
    print("=" * 66)
    print("  🏛️  ФИЛОСОФИЯ РЕЛИГИИ: СОВЕТ И СОФИСТЫ (ИНТЕРАКТИВНАЯ МАФИЯ)")
    print("=" * 66)
    print(f"  Локальный адрес (ПК):      http://localhost:{port}")
    print(f"  Адрес в сети Wi-Fi (LAN):  http://{lan_ip}:{port}")
    print(f"  Панель администратора:     http://localhost:{port}/admin")
    print(f"  PIN администратора:        {engine.admin_pin}")
    print(f"  Код комнаты:               {engine.room_code}")
    print(f"  Ссылка для студентов:      http://{lan_ip}:{port}/join/{engine.room_code}")
    print("=" * 66)
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        server.server_close()


if __name__ == "__main__":
    run_server()
