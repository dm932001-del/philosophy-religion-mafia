# -*- coding: utf-8 -*-
"""
Игровой движок «Философия религии: Совет и Софисты (Мафия)»
с серверной системой античита, фиксацией времени выхода и панелью администратора.
"""

import csv
import io
import os
import queue
import random
import string
import threading
import time
import uuid
from datetime import datetime

import questions as qbank


ROLES_META = {
    "mafia": {
        "key": "mafia",
        "name": "Софист (Мафия)",
        "team": "mafia",
        "icon": "🎭",
        "color": "#e11d48",
        "description": (
            "Тайный манипулятор Совета. Ночью вы с союзниками выбираете, кого из Мыслителей "
            "исключить из диспута. Днём скрывайте свою роль и отводите подозрения."
        ),
    },
    "detective": {
        "key": "detective",
        "name": "Мудрец (Комиссар)",
        "team": "citizens",
        "icon": "🔮",
        "color": "#38bdf8",
        "description": (
            "Искатель Истины. Каждую ночь вы можете проверить одного участника и узнать, "
            "является ли он Софистом или Мирным Мыслителем."
        ),
    },
    "doctor": {
        "key": "doctor",
        "name": "Хранитель (Доктор)",
        "team": "citizens",
        "icon": "🛡️",
        "color": "#10b981",
        "description": (
            "Защитник духовного единства. Каждую ночь вы можете укрыть одного участника "
            "от исключения Софистами (нельзя защищать одного и того же две ночи подряд)."
        ),
    },
    "citizen": {
        "key": "citizen",
        "name": "Мыслитель (Мирный)",
        "team": "citizens",
        "icon": "📜",
        "color": "#d4af37",
        "description": (
            "Честный философ Совета. Зарабатывайте баллы в философских испытаниях, "
            "анализируйте аргументы и помогите разоблачить всех Софистов на дневном голосовании."
        ),
    },
}

PHASE_NAMES = {
    "lobby": "Лобби (сбор участников)",
    "roles": "Раздача тайных ролей",
    "trial": "Философское испытание",
    "trial_results": "Итоги испытания",
    "night": "Ночь в Совете",
    "morning": "Утренние вести",
    "day_vote": "Дневной диспут и голосование",
    "finished": "Финал игры",
}

NIGHT_REFLECTIONS = [
    "«Адамзаттың бәрін сүй бауырым деп» — Абай Кунанбайулы",
    "«Религия — это чувство и вкус к бесконечному» — Ф. Шлейермахер",
    "«Вера начинается именно там, где заканчивается сухой расчёт» — С. Кьеркегор",
    "«Животные хороши не только для еды, но прежде всего чтобы мыслить» — К. Леви-Стросс",
    "«Истинное знание очищает сердце, а гордыня затмевает разум» — Ходжа Ахмед Яссауи",
    "«Поступай с другим так, как хочешь, чтобы поступали с тобой» — Золотое правило нравственности",
    "«Светскость — это пространство уважительного равенства всех убеждений»",
]


def fmt_time(ts=None):
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def fmt_datetime(ts=None):
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def gen_room_code(length=6):
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(random.choice(chars) for _ in range(length))


class GameEngine:
    def __init__(self):
        self.lock = threading.RLock()
        self.admin_pin = os.environ.get("ADMIN_PIN", "2026")
        self.room_code = gen_room_code(6)
        self.room_title = "Философия религии: Совет и Софисты"
        self.phase = "lobby"
        self.round_num = 0
        self.timer_end = None
        self.timer_paused = False
        self.timer_remaining_on_pause = 0
        self.winner = None  # "citizens" | "mafia" | None
        self.winner_reason = ""

        # Settings
        self.settings = {
            "enabled_topics": [t["id"] for t in qbank.TOPICS],
            "mafia_count": 0,  # 0 = auto
            "enable_detective": True,
            "enable_doctor": True,
            "trial_duration": 45,
            "night_duration": 40,
            "day_duration": 75,
            "roles_duration": 12,
            "allow_dead_quiz": True,
            "allow_day_chat": True,
            "anticheat_mode": "strict",  # "strict" | "instant" | "warn_only"
            "annul_scope": "total",  # "total" | "round"
            "away_threshold_sec": 3,
            "max_exits": 2,
            "fullscreen_prompt": True,
        }

        # Players: player_id -> dict
        self.players = {}
        self.token_to_pid = {}
        self.banned_names = set()
        self.banned_tokens = set()

        # Trial state
        self.used_question_ids = set()
        self.forced_next_topic = None
        self.forced_next_question_id = None
        self.current_trial = None  # {question_id, topic_id, topic_short, question, options, correct_idx, explanation, started_at, answers: {pid: ...}}

        # Night state
        self.night_actions = {
            "mafia_votes": {},  # pid -> target_pid
            "detective_target": None,
            "detective_result": None,  # {target_pid, target_name, is_mafia}
            "doctor_target": None,
        }
        self.last_doctor_target = None
        self.morning_report = None  # {eliminated_pid, eliminated_name, saved, message}

        # Day vote state
        self.day_votes = {}  # voter_pid -> target_pid ("skip" for skip)
        self.day_vote_result = None

        # Chats & logs
        self.day_chat = []  # [{id, sender, group, text, time, system}]
        self.mafia_chat = []  # [{id, sender, text, time}]
        self.anticheat_feed = []  # Global reverse-chronological feed of violations
        self.announcements = []  # Admin broadcasts

        # SSE subscribers: sub_id -> {"queue": Queue, "role": "admin"|"player", "pid": pid|None}
        self.subscribers = {}

        # Background ticker
        self._stop_event = threading.Event()
        self._ticker_thread = threading.Thread(target=self._ticker_loop, daemon=True)
        self._ticker_thread.start()

    # ------------------------------------------------------------------
    # SSE Pub/Sub
    # ------------------------------------------------------------------
    def subscribe(self, role="player", pid=None):
        sub_id = uuid.uuid4().hex
        q = queue.Queue(maxsize=100)
        with self.lock:
            self.subscribers[sub_id] = {"queue": q, "role": role, "pid": pid}
            if pid and pid in self.players:
                self.players[pid]["online"] = True
                self.players[pid]["last_seen"] = time.time()
        self.broadcast_state()
        return sub_id, q

    def unsubscribe(self, sub_id):
        with self.lock:
            sub = self.subscribers.pop(sub_id, None)
            if sub and sub["pid"] and sub["pid"] in self.players:
                pid = sub["pid"]
                still_connected = any(s["pid"] == pid for s in self.subscribers.values())
                if not still_connected:
                    self.players[pid]["online"] = False
                    self.players[pid]["last_seen"] = time.time()
        self.broadcast_state()

    def _push_event(self, sub, event_type, payload):
        try:
            sub["queue"].put_nowait({"event": event_type, "data": payload})
        except queue.Full:
            try:
                sub["queue"].get_nowait()
                sub["queue"].put_nowait({"event": event_type, "data": payload})
            except Exception:
                pass

    def broadcast_state(self):
        with self.lock:
            subs = list(self.subscribers.values())
            for sub in subs:
                if sub["role"] == "admin":
                    state = self.get_admin_state()
                else:
                    state = self.get_player_state(sub["pid"])
                self._push_event(sub, "state", state)

    def broadcast_toast(self, message, level="info", admin_only=False, target_pid=None):
        with self.lock:
            for sub in list(self.subscribers.values()):
                if admin_only and sub["role"] != "admin":
                    continue
                if target_pid and sub["pid"] != target_pid:
                    continue
                self._push_event(sub, "toast", {"message": message, "level": level, "time": fmt_time()})

    # ------------------------------------------------------------------
    # Background Ticker (Timers + Live Anti-Cheat Enforcement)
    # ------------------------------------------------------------------
    def _ticker_loop(self):
        while not self._stop_event.is_set():
            time.sleep(1.0)
            need_broadcast = False
            with self.lock:
                now = time.time()
                # 1. Check currently-away players for live threshold enforcement
                if self.phase in ("roles", "trial", "night", "day_vote"):
                    mode = self.settings["anticheat_mode"]
                    threshold = float(self.settings["away_threshold_sec"])
                    for p in self.players.values():
                        if p["kicked"]:
                            continue
                        if p["is_away"] and p["away_since"]:
                            elapsed = now - p["away_since"]
                            # Trigger live enforcement once per absence if threshold breached
                            if not p.get("_away_enforced_current") and (
                                mode == "instant" or (mode == "strict" and elapsed >= threshold)
                            ):
                                p["_away_enforced_current"] = True
                                self._apply_anticheat_penalty(
                                    p,
                                    reason=f"Отсутствие в приложении > {elapsed:.1f} сек (фаза: {PHASE_NAMES.get(self.phase, self.phase)})",
                                    duration_sec=elapsed,
                                )
                                need_broadcast = True

                # 2. Check phase timer auto-advance
                if self.timer_end and not self.timer_paused and now >= self.timer_end:
                    self.timer_end = None
                    self._on_timer_expired()
                    need_broadcast = True

            if need_broadcast:
                self.broadcast_state()

    def _on_timer_expired(self):
        if self.phase == "roles":
            self._start_trial()
        elif self.phase == "trial":
            self._finish_trial()
        elif self.phase == "night":
            self._resolve_night()
        elif self.phase == "day_vote":
            self._resolve_day_vote()

    def _set_timer(self, seconds):
        if seconds and seconds > 0:
            self.timer_end = time.time() + seconds
            self.timer_paused = False
            self.timer_remaining_on_pause = 0
        else:
            self.timer_end = None
            self.timer_paused = False
            self.timer_remaining_on_pause = 0

    def get_remaining_seconds(self):
        if self.timer_paused:
            return max(0, int(round(self.timer_remaining_on_pause)))
        if not self.timer_end:
            return 0
        return max(0, int(round(self.timer_end - time.time())))

    # ------------------------------------------------------------------
    # Player Join & Auth
    # ------------------------------------------------------------------
    def join_player(self, name, group, room_code, existing_token=None):
        with self.lock:
            code = (room_code or "").strip().upper()
            if code != self.room_code:
                return None, "Неверный код комнаты. Проверьте ссылку от преподавателя."

            # Reconnect by existing token
            if existing_token and existing_token in self.token_to_pid:
                if existing_token in self.banned_tokens:
                    return None, "Вы заблокированы администратором в этой игре."
                pid = self.token_to_pid[existing_token]
                p = self.players.get(pid)
                if p and not p["kicked"]:
                    p["online"] = True
                    p["last_seen"] = time.time()
                    self.broadcast_state()
                    return {"player_id": pid, "token": existing_token}, None

            clean_name = " ".join((name or "").strip().split())
            clean_group = " ".join((group or "").strip().split())
            if len(clean_name) < 2:
                return None, "Введите ваше ФИО (минимум 2 символа)."
            if len(clean_name) > 60:
                clean_name = clean_name[:60]
            if len(clean_group) > 30:
                clean_group = clean_group[:30]

            if clean_name.lower() in self.banned_names:
                return None, "Этот участник заблокирован администратором."

            # Prevent duplicate active names (case-insensitive)
            for p in self.players.values():
                if not p["kicked"] and p["name"].lower() == clean_name.lower():
                    return None, "Студент с таким именем уже в комнате. Укажите фамилию или отчество."

            pid = "p_" + uuid.uuid4().hex[:8]
            token = uuid.uuid4().hex
            now = time.time()

            # Allow late joiners as observers or alive in lobby
            is_alive = self.phase == "lobby"
            role = None if self.phase == "lobby" else "citizen"

            player = {
                "id": pid,
                "token": token,
                "name": clean_name,
                "group": clean_group or "Без группы",
                "joined_at": fmt_time(now),
                "online": True,
                "last_seen": now,
                "alive": is_alive,
                "kicked": False,
                "role": role,
                "score": 0,
                "round_score": 0,
                "correct_answers": 0,
                "total_answers": 0,
                "points_annulled": False,
                "annulled_points_lost": 0,
                "annul_reason": "",
                # Anti-cheat tracking
                "is_away": False,
                "away_since": None,
                "away_since_str": None,
                "_away_enforced_current": False,
                "away_count": 0,
                "total_away_sec": 0.0,
                "violations": [],  # list of dicts
                "detective_notes": [],  # private checks for detective
            }
            self.players[pid] = player
            self.token_to_pid[token] = pid

            self._add_system_chat(f"🎓 {clean_name} ({player['group']}) присоединился к Совету.")
            self.broadcast_state()
            return {"player_id": pid, "token": token}, None

    def get_player_by_token(self, token):
        with self.lock:
            pid = self.token_to_pid.get(token)
            if not pid:
                return None
            p = self.players.get(pid)
            if not p or p["kicked"]:
                return None
            return p

    # ------------------------------------------------------------------
    # Anti-Cheat Tracking & Enforcement
    # ------------------------------------------------------------------
    def record_anticheat_event(self, token, event_type, detail=""):
        with self.lock:
            p = self.get_player_by_token(token)
            if not p:
                return False
            now = time.time()
            now_str = fmt_time(now)
            in_active_phase = self.phase in ("roles", "trial", "night", "day_vote")
            phase_label = PHASE_NAMES.get(self.phase, self.phase)

            if event_type == "leave":
                if p["is_away"]:
                    return True  # already marked away
                p["is_away"] = True
                p["away_since"] = now
                p["away_since_str"] = now_str
                p["_away_enforced_current"] = False
                p["away_count"] += 1

                entry = {
                    "id": uuid.uuid4().hex[:8],
                    "player_id": p["id"],
                    "player_name": p["name"],
                    "player_group": p["group"],
                    "type": "leave",
                    "type_label": "Выход из приложения / смена вкладки",
                    "detail": detail or "Потеря фокуса окна",
                    "phase": self.phase,
                    "phase_label": phase_label,
                    "left_at": now_str,
                    "returned_at": None,
                    "duration_sec": None,
                    "timestamp": now,
                    "penalized": False,
                    "active_phase": in_active_phase,
                }
                p["violations"].insert(0, entry)
                self.anticheat_feed.insert(0, entry)
                self.anticheat_feed = self.anticheat_feed[:200]

                # Instant mode or exceeded max_exits triggers immediately in active phase
                mode = self.settings["anticheat_mode"]
                if in_active_phase:
                    if mode == "instant":
                        p["_away_enforced_current"] = True
                        entry["penalized"] = True
                        self._apply_anticheat_penalty(
                            p,
                            reason=f"Мгновенный античит: выход из приложения в {now_str} ({phase_label})",
                            duration_sec=0,
                        )
                    elif mode == "strict" and p["away_count"] >= int(self.settings["max_exits"]):
                        p["_away_enforced_current"] = True
                        entry["penalized"] = True
                        self._apply_anticheat_penalty(
                            p,
                            reason=f"Превышен лимит выходов ({p['away_count']}) в {now_str} ({phase_label})",
                            duration_sec=0,
                        )
                    else:
                        self.broadcast_toast(
                            f"⚠️ Античит: {p['name']} вышел из приложения в {now_str}!",
                            level="warning",
                            admin_only=True,
                        )

                self.broadcast_state()
                return True

            elif event_type == "return":
                if not p["is_away"]:
                    return True
                duration = round(max(0.1, now - (p["away_since"] or now)), 1)
                p["is_away"] = False
                p["total_away_sec"] = round(p["total_away_sec"] + duration, 1)

                # Update latest open leave entry
                open_entry = None
                for v in p["violations"]:
                    if v["type"] == "leave" and v["returned_at"] is None:
                        v["returned_at"] = now_str
                        v["duration_sec"] = duration
                        open_entry = v
                        break

                was_enforced = p.get("_away_enforced_current", False)
                p["away_since"] = None
                p["away_since_str"] = None
                p["_away_enforced_current"] = False

                mode = self.settings["anticheat_mode"]
                threshold = float(self.settings["away_threshold_sec"])
                if in_active_phase and not was_enforced:
                    if mode == "strict" and duration >= threshold:
                        if open_entry:
                            open_entry["penalized"] = True
                        self._apply_anticheat_penalty(
                            p,
                            reason=f"Выход из приложения на {duration} сек (с {open_entry['left_at'] if open_entry else '?'} по {now_str})",
                            duration_sec=duration,
                        )
                    else:
                        self.broadcast_toast(
                            f"👁️ {p['name']} вернулся в {now_str} (отсутствовал {duration} сек)",
                            level="info",
                            admin_only=True,
                        )
                self.broadcast_state()
                return True

            elif event_type in ("copy", "devtools", "contextmenu", "fullscreen_exit"):
                labels = {
                    "copy": "Попытка копирования текста",
                    "devtools": "Попытка открыть DevTools / консоль",
                    "contextmenu": "Попытка открыть контекстное меню",
                    "fullscreen_exit": "Выход из полноэкранного режима",
                }
                entry = {
                    "id": uuid.uuid4().hex[:8],
                    "player_id": p["id"],
                    "player_name": p["name"],
                    "player_group": p["group"],
                    "type": event_type,
                    "type_label": labels.get(event_type, event_type),
                    "detail": detail,
                    "phase": self.phase,
                    "phase_label": phase_label,
                    "left_at": now_str,
                    "returned_at": now_str,
                    "duration_sec": 0,
                    "timestamp": now,
                    "penalized": False,
                    "active_phase": in_active_phase,
                }
                p["violations"].insert(0, entry)
                self.anticheat_feed.insert(0, entry)
                self.anticheat_feed = self.anticheat_feed[:200]

                if in_active_phase and event_type == "devtools" and self.settings["anticheat_mode"] != "warn_only":
                    entry["penalized"] = True
                    self._apply_anticheat_penalty(
                        p,
                        reason=f"Попытка открыть инструменты разработчика в {now_str}",
                        duration_sec=0,
                    )
                else:
                    self.broadcast_toast(
                        f"⚠️ {p['name']}: {labels.get(event_type, event_type)} ({now_str})",
                        level="warning",
                        admin_only=True,
                    )
                self.broadcast_state()
                return True
        return False

    def _apply_anticheat_penalty(self, player, reason, duration_sec=0):
        scope = self.settings["annul_scope"]
        lost = 0
        if scope == "total":
            lost = player["score"]
            player["annulled_points_lost"] += lost
            player["score"] = 0
            player["round_score"] = 0
            player["points_annulled"] = True
            player["annul_reason"] = reason
            # Also nullify current trial answer if already submitted
            if self.current_trial and player["id"] in self.current_trial["answers"]:
                self.current_trial["answers"][player["id"]]["points"] = 0
                self.current_trial["answers"][player["id"]]["annulled"] = True
        else:
            # Annul round points only
            lost = player["round_score"]
            player["score"] = max(0, player["score"] - lost)
            player["round_score"] = 0
            player["annulled_points_lost"] += lost
            player["points_annulled"] = True
            player["annul_reason"] = reason
            if self.current_trial and player["id"] in self.current_trial["answers"]:
                self.current_trial["answers"][player["id"]]["points"] = 0
                self.current_trial["answers"][player["id"]]["annulled"] = True

        # Notify admin & student
        self.broadcast_toast(
            f"🚨 АННУЛИРОВАНИЕ БАЛЛОВ: {player['name']} — {reason} (списано {lost} б.)",
            level="danger",
            admin_only=True,
        )
        self.broadcast_toast(
            f"🚨 Античит зафиксировал нарушение! Ваши баллы аннулированы ({'все баллы' if scope == 'total' else 'за раунд'}).",
            level="danger",
            target_pid=player["id"],
        )

    # ------------------------------------------------------------------
    # Game Flow Controls (Admin)
    # ------------------------------------------------------------------
    def start_game(self):
        with self.lock:
            active_players = [p for p in self.players.values() if not p["kicked"]]
            if len(active_players) < 2:
                return False, "Для старта нужно минимум 2 подключённых студента (рекомендуется 4+)."

            # Reset stats for new game
            self.round_num = 1
            self.winner = None
            self.winner_reason = ""
            self.used_question_ids.clear()
            self.current_trial = None
            self.morning_report = None
            self.day_vote_result = None
            self.last_doctor_target = None
            self.day_chat = []
            self.mafia_chat = []

            for p in active_players:
                p["alive"] = True
                p["score"] = 0
                p["round_score"] = 0
                p["correct_answers"] = 0
                p["total_answers"] = 0
                p["points_annulled"] = False
                p["annulled_points_lost"] = 0
                p["annul_reason"] = ""
                p["detective_notes"] = []

            # Assign roles
            n = len(active_players)
            mafia_cfg = int(self.settings["mafia_count"])
            if mafia_cfg <= 0:
                if n <= 5:
                    mafia_n = 1
                elif n <= 9:
                    mafia_n = 2
                elif n <= 14:
                    mafia_n = 3
                else:
                    mafia_n = max(3, n // 4)
            else:
                mafia_n = min(mafia_cfg, max(1, (n - 1) // 2))

            shuffled = list(active_players)
            random.shuffle(shuffled)
            idx = 0
            for _ in range(mafia_n):
                shuffled[idx]["role"] = "mafia"
                idx += 1
            if self.settings["enable_detective"] and idx < n - 1:
                shuffled[idx]["role"] = "detective"
                idx += 1
            if self.settings["enable_doctor"] and idx < n - 1:
                shuffled[idx]["role"] = "doctor"
                idx += 1
            while idx < n:
                shuffled[idx]["role"] = "citizen"
                idx += 1

            self.phase = "roles"
            self._set_timer(int(self.settings["roles_duration"]))
            self._add_system_chat(
                f"🏛️ Совет Философов открыт! Участников: {n}. Тайные роли распределены."
            )
            self.broadcast_state()
            return True, "Игра запущена! Роли распределены."

    def next_phase(self):
        with self.lock:
            if self.phase == "lobby":
                return self.start_game()
            elif self.phase == "roles":
                self._start_trial()
            elif self.phase == "trial":
                self._finish_trial()
            elif self.phase == "trial_results":
                self._start_night()
            elif self.phase == "night":
                self._resolve_night()
            elif self.phase == "morning":
                if self._check_winner():
                    self.broadcast_state()
                    return True, "Игра завершена!"
                self._start_day_vote()
            elif self.phase == "day_vote":
                self._resolve_day_vote()
            elif self.phase == "finished":
                return False, "Игра уже завершена. Нажмите «Новая игра / В лобби»."
            self.broadcast_state()
            return True, f"Переход к фазе: {PHASE_NAMES.get(self.phase, self.phase)}"

    def jump_to_phase(self, target_phase):
        with self.lock:
            if target_phase == "trial":
                self._start_trial()
            elif target_phase == "night":
                self._start_night()
            elif target_phase == "day_vote":
                self._start_day_vote()
            elif target_phase == "finished":
                self.phase = "finished"
                self._set_timer(0)
                if not self.winner:
                    self.winner = "draw"
                    self.winner_reason = "Игра завершена преподавателем."
            elif target_phase == "lobby":
                self.reset_to_lobby()
                return True, "Возврат в лобби."
            self.broadcast_state()
            return True, f"Фаза переключена: {PHASE_NAMES.get(self.phase, self.phase)}"

    def reset_to_lobby(self):
        with self.lock:
            self.phase = "lobby"
            self.round_num = 0
            self.winner = None
            self.winner_reason = ""
            self.current_trial = None
            self.morning_report = None
            self.day_vote_result = None
            self._set_timer(0)
            for p in self.players.values():
                if not p["kicked"]:
                    p["alive"] = True
                    p["role"] = None
            self._add_system_chat("🔄 Преподаватель вернул комнату в Лобби для новой партии.")
            self.broadcast_state()

    def _pick_question(self):
        all_q = qbank.get_all_questions()
        if self.forced_next_question_id:
            for q in all_q:
                if q["id"] == self.forced_next_question_id:
                    self.forced_next_question_id = None
                    return q
            self.forced_next_question_id = None

        enabled = set(self.settings["enabled_topics"] or [t["id"] for t in qbank.TOPICS])
        pool = [q for q in all_q if q["topic_id"] in enabled]
        if self.forced_next_topic:
            topic_pool = [q for q in all_q if q["topic_id"] == int(self.forced_next_topic)]
            if topic_pool:
                pool = topic_pool
            self.forced_next_topic = None

        if not pool:
            pool = all_q

        unused = [q for q in pool if q["id"] not in self.used_question_ids]
        if not unused:
            unused = pool
        q = random.choice(unused)
        self.used_question_ids.add(q["id"])
        return q

    def _start_trial(self):
        q = self._pick_question()
        # Shuffle options server-side so correct index is random every time!
        indexed_opts = list(enumerate(q["options"]))
        random.shuffle(indexed_opts)
        new_options = [text for _, text in indexed_opts]
        new_correct = next(i for i, (orig_i, _) in enumerate(indexed_opts) if orig_i == q["correct"])

        topic_obj = next((t for t in qbank.TOPICS if t["id"] == q["topic_id"]), {"id": q["topic_id"], "short": f"Тема {q['topic_id']}", "title": f"Тема {q['topic_id']}"})

        for p in self.players.values():
            p["round_score"] = 0

        self.current_trial = {
            "question_id": q["id"],
            "topic_id": q["topic_id"],
            "topic_short": topic_obj["short"],
            "topic_title": topic_obj["title"],
            "question": q["question"],
            "options": new_options,
            "correct_idx": new_correct,
            "explanation": q["explanation"],
            "started_at": time.time(),
            "duration": int(self.settings["trial_duration"]),
            "answers": {},  # pid -> {option_idx, is_correct, points, elapsed, annulled}
            "revealed": False,
        }
        self.phase = "trial"
        self._set_timer(int(self.settings["trial_duration"]))
        self._add_system_chat(f"⚖️ Раунд {self.round_num}: Философское испытание — {topic_obj['short']}.")

    def submit_trial_answer(self, token, option_idx):
        with self.lock:
            p = self.get_player_by_token(token)
            if not p:
                return False, "Сессия не найдена."
            if self.phase != "trial" or not self.current_trial:
                return False, "Сейчас не время для ответа на вопрос."
            if not p["alive"] and not self.settings["allow_dead_quiz"]:
                return False, "Выбывшие участники не отвечают в этом режиме."
            if p["id"] in self.current_trial["answers"]:
                return False, "Вы уже отправили ответ."

            try:
                opt = int(option_idx)
            except Exception:
                return False, "Некорректный вариант ответа."
            if opt < 0 or opt >= len(self.current_trial["options"]):
                return False, "Некорректный вариант ответа."

            elapsed = round(max(0.1, time.time() - self.current_trial["started_at"]), 1)
            is_correct = opt == self.current_trial["correct_idx"]
            points = 0
            if is_correct:
                dur = max(1, self.current_trial["duration"])
                speed_bonus = int(round(5 * max(0.0, (dur - elapsed) / dur)))
                points = 10 + speed_bonus

            # If player's points are already annulled in total mode? Still let them answer,
            # or if they were caught cheating during THIS trial, points = 0.
            annulled_now = False
            if p["is_away"]:
                points = 0
                annulled_now = True

            p["total_answers"] += 1
            if is_correct:
                p["correct_answers"] += 1
            p["round_score"] = points
            p["score"] += points

            self.current_trial["answers"][p["id"]] = {
                "option_idx": opt,
                "is_correct": is_correct,
                "points": points,
                "elapsed": elapsed,
                "annulled": annulled_now,
            }

            # Auto-finish trial if all eligible online players answered
            eligible = [
                pl for pl in self.players.values()
                if not pl["kicked"] and pl["online"] and (pl["alive"] or self.settings["allow_dead_quiz"])
            ]
            if eligible and all(pl["id"] in self.current_trial["answers"] for pl in eligible):
                self._finish_trial()

            self.broadcast_state()
            return True, "Ответ принят!"

    def _finish_trial(self):
        if self.current_trial:
            self.current_trial["revealed"] = True
        self.phase = "trial_results"
        self._set_timer(0)  # Teacher discusses answer/explanation and clicks Next Phase

    def _start_night(self):
        self.night_actions = {
            "mafia_votes": {},
            "detective_target": None,
            "detective_result": None,
            "doctor_target": None,
        }
        self.phase = "night"
        self._set_timer(int(self.settings["night_duration"]))
        self._add_system_chat(f"🌙 Наступила Ночь {self.round_num}. Софисты, Мудрец и Хранитель делают свой выбор.")

    def submit_night_action(self, token, target_pid):
        with self.lock:
            p = self.get_player_by_token(token)
            if not p or not p["alive"] or self.phase != "night":
                return False, "Ночное действие сейчас недоступно."
            target = self.players.get(target_pid)
            if not target or not target["alive"] or target["kicked"]:
                return False, "Некорректная цель."

            role = p["role"]
            if role == "mafia":
                if target["role"] == "mafia":
                    return False, "Нельзя выбирать союзника-Софиста."
                self.night_actions["mafia_votes"][p["id"]] = target_pid
                self.broadcast_state()
                return True, f"Вы проголосовали за исключение {target['name']}."

            elif role == "detective":
                if self.night_actions["detective_target"] is not None:
                    return False, "Вы уже провели проверку этой ночью."
                if target_pid == p["id"]:
                    return False, "Нельзя проверять самого себя."
                is_mafia = target["role"] == "mafia"
                self.night_actions["detective_target"] = target_pid
                res = {
                    "round": self.round_num,
                    "target_pid": target_pid,
                    "target_name": target["name"],
                    "is_mafia": is_mafia,
                }
                self.night_actions["detective_result"] = res
                p["detective_notes"].insert(0, res)
                self.broadcast_state()
                verdict = "СОФИСТ (МАФИЯ) 🎭" if is_mafia else "Мирный Мыслитель 📜"
                return True, f"Результат проверки {target['name']}: {verdict}"

            elif role == "doctor":
                if self.last_doctor_target == target_pid and len([x for x in self.players.values() if x["alive"] and not x["kicked"]]) > 2:
                    return False, "Нельзя защищать одного и того же участника две ночи подряд."
                self.night_actions["doctor_target"] = target_pid
                self.broadcast_state()
                return True, f"Вы укрыли {target['name']} щитом Хранителя."

            return False, "У вашей роли нет ночного действия."

    def _resolve_night(self):
        mafia_votes = self.night_actions["mafia_votes"]
        target_pid = None
        if mafia_votes:
            counts = {}
            for t in mafia_votes.values():
                counts[t] = counts.get(t, 0) + 1
            max_v = max(counts.values())
            top = [t for t, c in counts.items() if c == max_v]
            target_pid = random.choice(top)

        doc_target = self.night_actions["doctor_target"]
        self.last_doctor_target = doc_target

        if target_pid and target_pid in self.players and self.players[target_pid]["alive"]:
            victim = self.players[target_pid]
            if doc_target == target_pid:
                self.morning_report = {
                    "eliminated_pid": None,
                    "eliminated_name": None,
                    "saved": True,
                    "message": "🛡️ Ночью Софисты предприняли попытку нападения, но Хранитель вовремя защитил жертву! Все участники остались в Совете.",
                }
            else:
                victim["alive"] = False
                self.morning_report = {
                    "eliminated_pid": victim["id"],
                    "eliminated_name": victim["name"],
                    "eliminated_role": ROLES_META[victim["role"]]["name"],
                    "saved": False,
                    "message": f"🕯️ Этим утром Совет не досчитался участника {victim['name']} ({victim['group']}). Софисты вывели его из диспута!",
                }
        else:
            self.morning_report = {
                "eliminated_pid": None,
                "eliminated_name": None,
                "saved": False,
                "message": "🌅 Ночь прошла спокойно. Никто из участников не пострадал.",
            }

        self._add_system_chat(self.morning_report["message"])
        self.phase = "morning"
        self._set_timer(0)
        self._check_winner()

    def _start_day_vote(self):
        self.day_votes = {}
        self.day_vote_result = None
        self.phase = "day_vote"
        self._set_timer(int(self.settings["day_duration"]))
        self._add_system_chat(
            f"☀️ Дневной диспут (Раунд {self.round_num}). Обсудите аргументы и проголосуйте, кто скрывается под маской Софиста!"
        )

    def submit_day_vote(self, token, target_pid):
        with self.lock:
            p = self.get_player_by_token(token)
            if not p or not p["alive"] or self.phase != "day_vote":
                return False, "Голосование сейчас недоступно."
            if target_pid != "skip":
                target = self.players.get(target_pid)
                if not target or not target["alive"] or target["kicked"]:
                    return False, "Некорректный кандидат."
                if target_pid == p["id"]:
                    return False, "Нельзя голосовать против самого себя."
            self.day_votes[p["id"]] = target_pid
            self.broadcast_state()
            return True, "Ваш голос учтён!"

    def _resolve_day_vote(self):
        counts = {}
        for t in self.day_votes.values():
            counts[t] = counts.get(t, 0) + 1

        exiled = None
        msg = "⚖️ Совет не смог прийти к единому мнению. Сегодня никто не исключён."
        if counts:
            max_v = max(counts.values())
            top = [t for t, c in counts.items() if c == max_v]
            if len(top) == 1 and top[0] != "skip":
                target_pid = top[0]
                if target_pid in self.players and self.players[target_pid]["alive"]:
                    exiled = self.players[target_pid]
                    exiled["alive"] = False
                    role_name = ROLES_META[exiled["role"]]["name"]
                    msg = f"⚖️ Решением Совета исключён {exiled['name']} ({exiled['group']}). Его истинная роль: {role_name}!"
                    # Bonus +5 points to citizens who voted out a mafia!
                    if exiled["role"] == "mafia":
                        for voter_id, voted_t in self.day_votes.items():
                            if voted_t == target_pid and voter_id in self.players:
                                v_pl = self.players[voter_id]
                                if not v_pl["points_annulled"] and v_pl["role"] != "mafia":
                                    v_pl["score"] += 5
            elif len(top) > 1:
                msg = "⚖️ Голоса разделились поровну (ничья). Сегодня никто не исключён."
            else:
                msg = "⚖️ Большинство воздержалось от исключения."

        self.day_vote_result = {
            "exiled_pid": exiled["id"] if exiled else None,
            "exiled_name": exiled["name"] if exiled else None,
            "exiled_role": ROLES_META[exiled["role"]]["name"] if exiled else None,
            "message": msg,
        }
        self._add_system_chat(msg)

        if self._check_winner():
            return

        # Next round starts with a new Philosophical Trial!
        self.round_num += 1
        self._start_trial()

    def _check_winner(self):
        alive = [p for p in self.players.values() if p["alive"] and not p["kicked"]]
        mafia_alive = [p for p in alive if p["role"] == "mafia"]
        good_alive = [p for p in alive if p["role"] != "mafia"]

        if len(mafia_alive) == 0:
            self.winner = "citizens"
            self.winner_reason = "Все Софисты разоблачены! Истина и Философия восторжествовали."
            self.phase = "finished"
            self._set_timer(0)
            for p in self.players.values():
                if not p["kicked"] and p["role"] != "mafia" and not p["points_annulled"]:
                    p["score"] += 10
            self._add_system_chat("🏆 ПОБЕДА МЫСЛИТЕЛЕЙ! Все Софисты раскрыты (+10 бонусных баллов мирным без нарушений).")
            return True

        if len(mafia_alive) >= len(good_alive):
            self.winner = "mafia"
            self.winner_reason = "Софисты захватили большинство в Совете Философов!"
            self.phase = "finished"
            self._set_timer(0)
            for p in self.players.values():
                if not p["kicked"] and p["role"] == "mafia" and not p["points_annulled"]:
                    p["score"] += 10
            self._add_system_chat("🎭 ПОБЕДА СОФИСТОВ! Манипуляторы взяли верх в Совете (+10 бонусных баллов Софистам без нарушений).")
            return True

        return False

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------
    def send_chat(self, token, text, channel="day"):
        with self.lock:
            p = self.get_player_by_token(token)
            if not p:
                return False, "Сессия не найдена."
            msg = " ".join((text or "").strip().split())[:280]
            if not msg:
                return False, "Пустое сообщение."

            if channel == "mafia":
                if p["role"] != "mafia" or not p["alive"] or self.phase != "night":
                    return False, "Тайный чат Софистов доступен только живым Софистам ночью."
                self.mafia_chat.append({
                    "id": uuid.uuid4().hex[:8],
                    "sender": p["name"],
                    "text": msg,
                    "time": fmt_time(),
                })
                self.mafia_chat = self.mafia_chat[-100:]
            else:
                if not self.settings["allow_day_chat"]:
                    return False, "Общий чат временно отключён преподавателем."
                if not p["alive"] and self.phase not in ("lobby", "finished"):
                    return False, "Выбывшие участники не могут писать в дневной диспут."
                self.day_chat.append({
                    "id": uuid.uuid4().hex[:8],
                    "sender": p["name"],
                    "group": p["group"],
                    "text": msg,
                    "time": fmt_time(),
                    "system": False,
                })
                self.day_chat = self.day_chat[-150:]

            self.broadcast_state()
            return True, "Отправлено"

    def _add_system_chat(self, text):
        self.day_chat.append({
            "id": uuid.uuid4().hex[:8],
            "sender": "Совет",
            "group": "",
            "text": text,
            "time": fmt_time(),
            "system": True,
        })
        self.day_chat = self.day_chat[-150:]

    # ------------------------------------------------------------------
    # Admin Moderation & Settings
    # ------------------------------------------------------------------
    def admin_action(self, action, payload):
        with self.lock:
            pid = payload.get("player_id")
            p = self.players.get(pid) if pid else None

            if action == "kick" and p:
                p["kicked"] = True
                p["alive"] = False
                p["online"] = False
                self._add_system_chat(f"🚫 Администратор исключил {p['name']} из комнаты.")
                self.broadcast_toast("Вы были исключены из игры администратором.", level="danger", target_pid=pid)

            elif action == "ban" and p:
                p["kicked"] = True
                p["alive"] = False
                p["online"] = False
                self.banned_names.add(p["name"].lower())
                self.banned_tokens.add(p["token"])
                self._add_system_chat(f"⛔ Администратор заблокировал {p['name']}.")
                self.broadcast_toast("Вы заблокированы администратором.", level="danger", target_pid=pid)

            elif action == "eliminate" and p:
                p["alive"] = False
                self._add_system_chat(f"🕯️ Преподаватель вывел {p['name']} из активного диспута.")
                if self.phase not in ("lobby", "finished"):
                    self._check_winner()

            elif action == "revive" and p:
                p["alive"] = True
                self._add_system_chat(f"✨ Преподаватель вернул {p['name']} в игру.")

            elif action == "annul_points" and p:
                lost = p["score"]
                p["annulled_points_lost"] += lost
                p["score"] = 0
                p["round_score"] = 0
                p["points_annulled"] = True
                reason = payload.get("reason") or f"Аннулировано администратором вручную ({fmt_time()})"
                p["annul_reason"] = reason
                p["violations"].insert(0, {
                    "id": uuid.uuid4().hex[:8],
                    "player_id": p["id"],
                    "player_name": p["name"],
                    "player_group": p["group"],
                    "type": "manual_annul",
                    "type_label": "Ручное аннулирование баллов",
                    "detail": reason,
                    "phase": self.phase,
                    "phase_label": PHASE_NAMES.get(self.phase, self.phase),
                    "left_at": fmt_time(),
                    "returned_at": fmt_time(),
                    "duration_sec": 0,
                    "timestamp": time.time(),
                    "penalized": True,
                    "active_phase": True,
                })
                self.anticheat_feed.insert(0, p["violations"][0])
                self.broadcast_toast(f"🚨 Администратор аннулировал ваши баллы: {reason}", level="danger", target_pid=pid)

            elif action == "restore_points" and p:
                p["score"] += p["annulled_points_lost"]
                p["annulled_points_lost"] = 0
                p["points_annulled"] = False
                p["annul_reason"] = ""
                self.broadcast_toast("✅ Администратор восстановил ваши баллы.", level="success", target_pid=pid)

            elif action == "adjust_score" and p:
                delta = int(payload.get("delta", 0))
                p["score"] = max(0, p["score"] + delta)
                if delta > 0 and p["points_annulled"]:
                    p["points_annulled"] = False

            elif action == "toggle_pause":
                if self.timer_paused:
                    self.timer_paused = False
                    if self.timer_remaining_on_pause > 0:
                        self.timer_end = time.time() + self.timer_remaining_on_pause
                else:
                    if self.timer_end:
                        self.timer_remaining_on_pause = max(0, self.timer_end - time.time())
                        self.timer_end = None
                        self.timer_paused = True

            elif action == "add_time":
                sec = int(payload.get("seconds", 30))
                if self.timer_paused:
                    self.timer_remaining_on_pause += sec
                elif self.timer_end:
                    self.timer_end += sec
                else:
                    self._set_timer(sec)

            elif action == "announce":
                msg = (payload.get("message") or "").strip()[:300]
                if msg:
                    self.announcements.insert(0, {"text": msg, "time": fmt_time()})
                    self.announcements = self.announcements[:10]
                    self._add_system_chat(f"📢 Преподаватель: {msg}")
                    self.broadcast_toast(f"📢 Преподаватель: {msg}", level="info")

            elif action == "force_topic":
                tid = payload.get("topic_id")
                self.forced_next_topic = int(tid) if tid else None

            elif action == "force_question":
                qid = payload.get("question_id")
                self.forced_next_question_id = qid or None

            elif action == "new_room_code":
                self.room_code = gen_room_code(6)

            elif action == "clear_bans":
                self.banned_names.clear()
                self.banned_tokens.clear()

            elif action == "update_settings":
                new_s = payload.get("settings") or {}
                for k in self.settings:
                    if k in new_s:
                        self.settings[k] = new_s[k]

            else:
                return False, "Неизвестное действие или участник не найден."

            self.broadcast_state()
            return True, "Выполнено"

    # ------------------------------------------------------------------
    # State Serialization (Player vs Admin)
    # ------------------------------------------------------------------
    def _serialize_player_public(self, p, reveal_role=False):
        now = time.time()
        current_away_sec = round(now - p["away_since"], 1) if (p["is_away"] and p["away_since"]) else 0
        return {
            "id": p["id"],
            "name": p["name"],
            "group": p["group"],
            "online": p["online"],
            "alive": p["alive"],
            "score": p["score"],
            "round_score": p["round_score"],
            "correct_answers": p["correct_answers"],
            "total_answers": p["total_answers"],
            "points_annulled": p["points_annulled"],
            "away_count": p["away_count"],
            "is_away": p["is_away"],
            "current_away_sec": current_away_sec,
            "role": ROLES_META[p["role"]] if (reveal_role and p["role"]) else None,
        }

    def get_player_state(self, pid):
        with self.lock:
            me = self.players.get(pid)
            if not me or me["kicked"]:
                return {"kicked": True, "room_code": self.room_code}

            reveal_all = self.phase == "finished"
            players_list = []
            for p in self.players.values():
                if p["kicked"]:
                    continue
                # Reveal role if finished, or if self, or if both are mafia
                can_see = reveal_all or p["id"] == pid or (
                    me["role"] == "mafia" and p["role"] == "mafia" and self.phase != "lobby"
                )
                players_list.append(self._serialize_player_public(p, reveal_role=can_see))

            # Sort leaderboard in finished, otherwise join order
            if self.phase == "finished":
                players_list.sort(key=lambda x: (-x["score"], x["name"]))

            # Trial view (NEVER expose correct_idx while phase == "trial"!)
            trial_view = None
            if self.current_trial and self.phase in ("trial", "trial_results"):
                my_ans = self.current_trial["answers"].get(pid)
                trial_view = {
                    "topic_id": self.current_trial["topic_id"],
                    "topic_short": self.current_trial["topic_short"],
                    "topic_title": self.current_trial["topic_title"],
                    "question": self.current_trial["question"],
                    "options": self.current_trial["options"],
                    "answered": my_ans is not None,
                    "my_answer": my_ans["option_idx"] if my_ans else None,
                    "my_points": my_ans["points"] if my_ans else 0,
                    "answered_count": len(self.current_trial["answers"]),
                    "revealed": self.current_trial["revealed"],
                    "correct_idx": self.current_trial["correct_idx"] if self.current_trial["revealed"] else None,
                    "explanation": self.current_trial["explanation"] if self.current_trial["revealed"] else None,
                }

            # Night view
            night_view = None
            if self.phase == "night":
                role = me["role"]
                night_view = {
                    "reflection": NIGHT_REFLECTIONS[self.round_num % len(NIGHT_REFLECTIONS)],
                    "my_vote": self.night_actions["mafia_votes"].get(pid) if role == "mafia" else None,
                    "mafia_votes": self.night_actions["mafia_votes"] if role == "mafia" else None,
                    "mafia_chat": self.mafia_chat[-40:] if role == "mafia" else [],
                    "detective_done": self.night_actions["detective_target"] is not None if role == "detective" else False,
                    "detective_result": self.night_actions["detective_result"] if role == "detective" else None,
                    "detective_notes": me["detective_notes"] if role == "detective" else [],
                    "doctor_target": self.night_actions["doctor_target"] if role == "doctor" else None,
                    "last_doctor_target": self.last_doctor_target if role == "doctor" else None,
                }

            # Day vote tally
            vote_counts = {}
            for t in self.day_votes.values():
                vote_counts[t] = vote_counts.get(t, 0) + 1

            return {
                "kicked": False,
                "room_code": self.room_code,
                "room_title": self.room_title,
                "phase": self.phase,
                "phase_name": PHASE_NAMES.get(self.phase, self.phase),
                "round_num": self.round_num,
                "remaining_sec": self.get_remaining_seconds(),
                "timer_paused": self.timer_paused,
                "winner": self.winner,
                "winner_reason": self.winner_reason,
                "me": {
                    "id": me["id"],
                    "name": me["name"],
                    "group": me["group"],
                    "alive": me["alive"],
                    "role": ROLES_META[me["role"]] if me["role"] else None,
                    "score": me["score"],
                    "round_score": me["round_score"],
                    "correct_answers": me["correct_answers"],
                    "total_answers": me["total_answers"],
                    "points_annulled": me["points_annulled"],
                    "annul_reason": me["annul_reason"],
                    "away_count": me["away_count"],
                    "total_away_sec": me["total_away_sec"],
                    "detective_notes": me["detective_notes"],
                },
                "players": players_list,
                "trial": trial_view,
                "night": night_view,
                "morning_report": self.morning_report,
                "day_vote": {
                    "my_vote": self.day_votes.get(pid),
                    "counts": vote_counts,
                    "total_voted": len(self.day_votes),
                    "result": self.day_vote_result,
                },
                "day_chat": self.day_chat[-50:],
                "allow_day_chat": self.settings["allow_day_chat"],
                "allow_dead_quiz": self.settings["allow_dead_quiz"],
                "anticheat_policy": {
                    "mode": self.settings["anticheat_mode"],
                    "annul_scope": self.settings["annul_scope"],
                    "away_threshold_sec": self.settings["away_threshold_sec"],
                    "max_exits": self.settings["max_exits"],
                    "fullscreen_prompt": self.settings["fullscreen_prompt"],
                },
                "announcement": self.announcements[0] if self.announcements else None,
                "topics_count": len(self.settings["enabled_topics"]),
            }

    def get_admin_state(self):
        with self.lock:
            now = time.time()
            players_full = []
            for p in self.players.values():
                if p["kicked"]:
                    continue
                cur_away = round(now - p["away_since"], 1) if (p["is_away"] and p["away_since"]) else 0
                ans_obj = self.current_trial["answers"].get(p["id"]) if self.current_trial else None
                players_full.append({
                    "id": p["id"],
                    "name": p["name"],
                    "group": p["group"],
                    "joined_at": p["joined_at"],
                    "online": p["online"],
                    "alive": p["alive"],
                    "role": ROLES_META[p["role"]] if p["role"] else None,
                    "score": p["score"],
                    "round_score": p["round_score"],
                    "correct_answers": p["correct_answers"],
                    "total_answers": p["total_answers"],
                    "points_annulled": p["points_annulled"],
                    "annulled_points_lost": p["annulled_points_lost"],
                    "annul_reason": p["annul_reason"],
                    "is_away": p["is_away"],
                    "away_since_str": p["away_since_str"],
                    "current_away_sec": cur_away,
                    "away_count": p["away_count"],
                    "total_away_sec": p["total_away_sec"],
                    "violations_count": len(p["violations"]),
                    "violations": p["violations"][:30],
                    "answered_current": ans_obj is not None,
                    "answered_correct": ans_obj["is_correct"] if ans_obj else None,
                })

            players_full.sort(key=lambda x: (-int(x["is_away"]), -x["score"], x["name"]))

            vote_counts = {}
            for t in self.day_votes.values():
                vote_counts[t] = vote_counts.get(t, 0) + 1

            return {
                "room_code": self.room_code,
                "room_title": self.room_title,
                "phase": self.phase,
                "phase_name": PHASE_NAMES.get(self.phase, self.phase),
                "round_num": self.round_num,
                "remaining_sec": self.get_remaining_seconds(),
                "timer_paused": self.timer_paused,
                "winner": self.winner,
                "winner_reason": self.winner_reason,
                "settings": dict(self.settings),
                "forced_next_topic": self.forced_next_topic,
                "forced_next_question_id": self.forced_next_question_id,
                "players": players_full,
                "banned_count": len(self.banned_names),
                "trial": self.current_trial,
                "night_actions": self.night_actions if self.phase == "night" else None,
                "morning_report": self.morning_report,
                "day_vote": {
                    "counts": vote_counts,
                    "total_voted": len(self.day_votes),
                    "result": self.day_vote_result,
                },
                "day_chat": self.day_chat[-60:],
                "mafia_chat": self.mafia_chat[-40:],
                "anticheat_feed": self.anticheat_feed[:80],
                "topics": qbank.TOPICS,
                "questions_count": len(qbank.get_all_questions()),
            }

    # ------------------------------------------------------------------
    # CSV Export (UTF-8 BOM for Excel)
    # ------------------------------------------------------------------
    def export_csv(self):
        with self.lock:
            output = io.StringIO()
            output.write("\ufeff")  # UTF-8 BOM for Microsoft Excel
            writer = csv.writer(output, delimiter=";")
            writer.writerow([
                "ФИО",
                "Группа",
                "Роль",
                "Статус",
                "Итоговые баллы",
                "Правильных ответов",
                "Всего ответов",
                "Выходов из приложения",
                "Общее время вне приложения (сек)",
                "Баллы аннулированы",
                "Списано баллов",
                "Причина аннулирования",
                "Детали выходов (время)",
            ])
            all_p = sorted(self.players.values(), key=lambda x: (-x["score"], x["name"]))
            for p in all_p:
                role_name = ROLES_META[p["role"]]["name"] if p["role"] else "—"
                status = "Исключён админом" if p["kicked"] else ("Выжил" if p["alive"] else "Выбыл в игре")
                v_summary = " | ".join(
                    f"{v['left_at']}->{v['returned_at'] or 'не вернулся'} ({v['duration_sec'] or 0}с, {v['type_label']})"
                    for v in p["violations"][:15]
                )
                writer.writerow([
                    p["name"],
                    p["group"],
                    role_name,
                    status,
                    p["score"],
                    p["correct_answers"],
                    p["total_answers"],
                    p["away_count"],
                    p["total_away_sec"],
                    "Да" if p["points_annulled"] else "Нет",
                    p["annulled_points_lost"],
                    p["annul_reason"],
                    v_summary,
                ])
            return output.getvalue()
