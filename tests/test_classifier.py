import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tgosint.aggregate import build
from tgosint.analyze import (
    index_analyses,
    pick_targets,
    process_chunk,
    save_label,
    validate_run_args,
)
from tgosint.calibrate import evaluate
from tgosint.common import settings
from tgosint.dashboard import (
    load_analysis,
    load_criticism_events,
    load_promotions,
    load_review_queue,
)
from tgosint.gold import select_sample
from tgosint.pipeline import commands
from tgosint.store import connect
from tgosint.validation import event_is_own, validate_analysis


KNOWN_IDS = {"government_kz", "akimat", "tokayev"}
KNOWN_TECHNIQUES = {"accusation", "sarcasm", "factual_critique"}


def event(
    quote,
    target="Правительство",
    target_id="government_kz",
    critic=None,
    reason="за провал программы",
    source_voice="channel",
    channel_relation="endorses",
    confidence=0.9,
    techniques=None,
):
    critic = critic or ("Эксперт" if source_voice == "quoted_person" else "Редакция")
    return {
        "critic_raw": critic,
        "target_raw": target,
        "target_id": target_id,
        "target_type": "govbody",
        "reason": reason,
        "source_voice": source_voice,
        "channel_relation": channel_relation,
        "polarity": "critical",
        "strength": 0.8,
        "evidence_quote": quote,
        "confidence": confidence,
        "techniques": techniques or ["accusation"],
    }


def response(events=None, criticism=True, origin="own", confidence=0.9, promotion=None):
    return {
        "criticism_present": criticism,
        "post_origin": origin,
        "classification_confidence": confidence,
        "promotion_assessment": promotion or {
            "label": "no_signals",
            "subject_raw": "",
            "reason": "",
            "evidence_quote": "",
            "confidence": 0.9,
            "signals": [],
        },
        "criticism_events": events or [],
    }


def validate(data, text, forwarded=None):
    return validate_analysis(data, text, forwarded, KNOWN_IDS, KNOWN_TECHNIQUES)


class ValidationTests(unittest.TestCase):
    def test_neutral_corruption_news_is_not_criticism(self):
        text = "Президент заявил, что коррупция недопустима и поручил усилить контроль."
        result = validate(response(criticism=False), text)
        self.assertTrue(result["valid"])
        self.assertFalse(result["criticism_present"])
        self.assertEqual(result["criticism_events"], [])

    def test_quoted_accusation_is_not_channel_position(self):
        quote = "Министр провалил реформу"
        data = response([
            event(
                quote,
                target="Министр",
                target_id=None,
                critic="Эксперт",
                source_voice="quoted_person",
                channel_relation="neutral_reporting",
            )
        ], origin="mixed")
        result = validate(data, f'Эксперт заявил: "{quote}". Редакция приводит его слова.')
        self.assertTrue(result["valid"])
        self.assertFalse(event_is_own(result["criticism_events"][0]))

    def test_editorial_endorsement_is_channel_position(self):
        quote = "Министр провалил реформу"
        data = response([
            event(
                quote,
                target="Министр",
                target_id=None,
                critic="эксперта",
                source_voice="quoted_person",
                channel_relation="endorses",
            )
        ], origin="mixed")
        result = validate(data, f'Мы согласны с оценкой эксперта: "{quote}".')
        self.assertTrue(result["valid"])
        self.assertTrue(event_is_own(result["criticism_events"][0]))

    def test_rejection_is_preserved(self):
        quote = "Акимат разворовал бюджет"
        data = response([
            event(
                quote,
                target="Акимат",
                target_id="akimat",
                critic="Эксперт",
                source_voice="quoted_person",
                channel_relation="rejects",
            )
        ], origin="mixed")
        result = validate(data, f'Эксперт заявил: "{quote}". Ведомство это опровергло.')
        self.assertTrue(result["valid"])
        self.assertEqual(result["criticism_events"][0]["channel_relation"], "rejects")
        self.assertFalse(event_is_own(result["criticism_events"][0]))

    def test_sarcasm_and_low_confidence_go_to_review(self):
        quote = "Очередное блестящее решение акимата"
        data = response([
            event(
                quote,
                target="Акимат",
                target_id="akimat",
                confidence=0.55,
                techniques=["sarcasm"],
            )
        ], confidence=0.6)
        result = validate(data, quote + ": город снова затопило.")
        self.assertEqual(result["review_status"], "pending")
        self.assertIn("sarcasm", result["review_reasons"])
        self.assertIn("low_event_confidence", result["review_reasons"])

    def test_low_confidence_kazakh_criticism_goes_to_review(self):
        quote = "Әкімнің әрекеті масқара"
        data = response([
            event(
                quote,
                target="Әкім",
                target_id="akimat",
                confidence=0.6,
            )
        ], confidence=0.65)
        result = validate(data, quote + ", халық жауап талап етті.")
        self.assertTrue(result["valid"])
        self.assertEqual(result["review_status"], "pending")

    def test_multiple_targets_create_separate_events(self):
        first = "Правительство провалило программу"
        second = "акимат скрыл расходы"
        data = response([
            event(first),
            event(second, target="Акимат", target_id="akimat"),
        ])
        result = validate(data, first + ", а " + second + ".")
        self.assertTrue(result["valid"])
        self.assertEqual(len(result["criticism_events"]), 2)

    def test_nonexistent_quote_is_invalid(self):
        data = response([event("Этой цитаты нет")])
        result = validate(data, "Правительство представило программу.")
        self.assertFalse(result["valid"])
        self.assertIn("event_0_quote_not_in_text", result["validation_errors"])

    def test_unknown_target_id_is_removed_and_reviewed(self):
        quote = "Новый орган провалил программу"
        data = response([
            event(quote, target="Новый орган", target_id="invented_authority")
        ])
        result = validate(data, quote + ".")
        self.assertTrue(result["valid"])
        self.assertIsNone(result["criticism_events"][0]["target_id"])
        self.assertIn("new_target", result["review_reasons"])

    def test_missing_polarity_is_not_converted_to_negative(self):
        quote = "Правительство провалило программу"
        raw_event = event(quote)
        raw_event.pop("polarity")
        result = validate(response([raw_event]), quote + ".")
        self.assertFalse(result["valid"])
        self.assertEqual(result["criticism_events"][0]["polarity"], "unclear")

    def test_invented_target_text_is_invalid(self):
        quote = "Программа полностью провалена"
        data = response([event(quote, target="Несуществующее министерство", target_id=None)])
        result = validate(data, quote + ".")
        self.assertFalse(result["valid"])
        self.assertIn("event_0_target_not_in_text", result["validation_errors"])

    def test_critic_and_reason_are_required(self):
        quote = "Правительство провалило программу"
        raw_event = event(quote)
        raw_event.pop("critic_raw")
        raw_event.pop("reason")

        result = validate(response([raw_event]), quote + ".")

        self.assertFalse(result["valid"])
        self.assertIn("event_0_missing_critic", result["validation_errors"])
        self.assertIn("event_0_missing_reason", result["validation_errors"])

    def test_explicit_ad_requires_marker_and_evidence(self):
        text = "Реклама. Компания предлагает скидку 20 процентов."
        promotion = {
            "label": "explicit_ad",
            "subject_raw": "Компания",
            "reason": "материал прямо помечен как реклама",
            "evidence_quote": "Реклама.",
            "confidence": 0.99,
            "signals": ["ad_marker", "discount_or_offer"],
        }

        result = validate(response(criticism=False, promotion=promotion), text)

        self.assertTrue(result["valid"])
        self.assertEqual(result["promotion_label"], "explicit_ad")

    def test_likely_promotional_material_requires_review(self):
        text = "Компания открыла лучший сервис. Оформить заказ можно по ссылке."
        promotion = {
            "label": "likely_promotional",
            "subject_raw": "Компания",
            "reason": "односторонняя похвала и призыв оформить заказ",
            "evidence_quote": "Оформить заказ можно по ссылке.",
            "confidence": 0.82,
            "signals": ["one_sided_praise", "call_to_action"],
        }

        result = validate(response(criticism=False, promotion=promotion), text)

        self.assertTrue(result["valid"])
        self.assertEqual(result["review_status"], "pending")
        self.assertIn("promotion_review", result["review_reasons"])

    def test_likely_promotional_requires_two_signals(self):
        text = "Компания предлагает оформить заказ по ссылке."
        promotion = {
            "label": "likely_promotional",
            "subject_raw": "Компания",
            "reason": "есть призыв оформить заказ",
            "evidence_quote": "оформить заказ по ссылке",
            "confidence": 0.8,
            "signals": ["call_to_action"],
        }

        result = validate(response(criticism=False, promotion=promotion), text)

        self.assertFalse(result["valid"])
        self.assertIn(
            "likely_promotional_without_two_signals",
            result["validation_errors"],
        )

    def test_no_signal_explanation_is_discarded(self):
        promotion = {
            "label": "no_signals",
            "subject_raw": "Компания",
            "reason": "рекламных признаков нет",
            "evidence_quote": "Компания сообщила о результатах.",
            "confidence": 0.9,
            "signals": ["one_sided_praise"],
        }

        result = validate(
            response(criticism=False, promotion=promotion),
            "Компания сообщила о результатах.",
        )

        self.assertTrue(result["valid"])
        self.assertEqual(result["promotion_subject_raw"], "")
        self.assertEqual(result["promotion_signals"], [])

    def test_unknown_target_type_is_normalized(self):
        quote = "Организация провалила программу"
        raw_event = event(quote, target="Организация", target_id=None)
        raw_event["target_type"] = "organization"

        result = validate(response([raw_event]), quote + ".")

        self.assertTrue(result["valid"])
        self.assertEqual(result["criticism_events"][0]["target_type"], "other")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.temp_dir.name) / "test.db")
        self.conn.execute(
            "INSERT INTO channels(username,title,channel_type) VALUES('a','A','СМИ')"
        )
        self.conn.execute(
            "INSERT INTO channels(username,title,channel_type) VALUES('b','B','СМИ')"
        )

    def tearDown(self):
        self.conn.close()
        self.temp_dir.cleanup()

    def insert_post(self, channel, msg_id, text, forwarded=None, group=None):
        self.conn.execute(
            """INSERT INTO posts(channel,msg_id,text,fwd_from_channel,views)
               VALUES(?,?,?,?,?)""",
            (channel, msg_id, text, forwarded, 100),
        )
        self.conn.execute(
            "INSERT INTO post_meta(channel,msg_id,dup_group) VALUES(?,?,?)",
            (channel, msg_id, group),
        )
        self.conn.commit()

    def test_duplicates_are_analyzed_independently(self):
        quote = "Правительство провалило программу"
        text = quote + "."
        self.insert_post("a", 1, text, group="g1")
        self.insert_post("b", 2, text, forwarded="source", group="g1")
        rows = pick_targets(self.conn, settings())
        self.assertEqual({(row["channel"], row["msg_id"]) for row in rows}, {("a", 1), ("b", 2)})

    def test_completed_label_is_not_sent_again(self):
        text = "Правительство провалило программу."
        self.insert_post("a", 1, text)
        cfg = settings()
        cfg["analyze"]["model"] = "test-model"
        raw = response([event("Правительство провалило программу")])
        save_label(
            self.conn,
            "a",
            1,
            validate(raw, text),
            raw,
            "run",
            cfg["analyze"]["model"],
            cfg["analyze"]["prompt_version"],
        )
        self.conn.commit()
        self.assertEqual(pick_targets(self.conn, cfg), [])

    def test_limited_selection_is_balanced_between_channels(self):
        for msg_id in range(1, 5):
            self.insert_post("a", msg_id, f"Длинный текст канала A номер {msg_id}")
            self.insert_post("b", msg_id, f"Длинный текст канала B номер {msg_id}")

        rows = pick_targets(self.conn, settings(), limit=4)

        self.assertEqual([row["channel"] for row in rows], ["a", "b", "a", "b"])

    def test_aggregate_separates_any_and_own_criticism(self):
        own_text = "Правительство провалило программу."
        quoted_text = 'Эксперт сказал: "Акимат скрыл расходы".'
        self.insert_post("a", 1, own_text)
        self.insert_post("a", 2, quoted_text)

        own_raw = response([event("Правительство провалило программу")])
        quoted_raw = response([
            event(
                "Акимат скрыл расходы",
                target="Акимат",
                target_id="akimat",
                source_voice="quoted_person",
                channel_relation="neutral_reporting",
            )
        ], origin="mixed")
        save_label(self.conn, "a", 1, validate(own_raw, own_text), own_raw, "run", "model", "v2")
        save_label(
            self.conn,
            "a",
            2,
            validate(quoted_raw, quoted_text),
            quoted_raw,
            "run",
            "model",
            "v2",
        )
        self.conn.commit()

        analysis = build(self.conn, settings())
        channel = analysis["channels"][0]
        self.assertEqual(channel["criticism_any"], 2)
        self.assertEqual(channel["criticism_own"], 1)
        self.assertEqual(channel["reported_only"], 1)
        self.assertEqual(analysis["matrix"]["a"], {"government_kz": 1})

    def test_invalid_label_is_excluded_from_aggregate(self):
        text = "Правительство представило программу."
        self.insert_post("a", 1, text)
        raw = response([event("Несуществующая цитата")])
        normalized = validate(raw, text)
        save_label(self.conn, "a", 1, normalized, raw, "run", "model", "v2")
        self.conn.commit()

        analysis = build(self.conn, settings())
        channel = analysis["channels"][0]
        self.assertEqual(channel["labeled_valid"], 0)
        self.assertEqual(channel["criticism_own"], 0)
        self.assertEqual(analysis["quality"]["invalid"], 1)

    def test_pending_review_is_excluded_from_aggregate(self):
        text = "Правительство провалило программу."
        self.insert_post("a", 1, text)
        raw = response(
            [event("Правительство провалило программу", confidence=0.6)],
            confidence=0.6,
        )
        save_label(self.conn, "a", 1, validate(raw, text), raw, "run", "model", "v2")
        self.conn.commit()

        analysis = build(self.conn, settings())
        channel = analysis["channels"][0]
        self.assertEqual(channel["labeled_valid"], 0)
        self.assertEqual(channel["criticism_own"], 0)
        self.assertEqual(analysis["quality"]["pending_review"], 1)

    def test_automatic_pipeline_runs_all_stages(self):
        args = SimpleNamespace(skip_collect=False, dry_run=False, limit=None)

        stages = commands(args)

        self.assertEqual([stage[2] for stage in stages], [
            "tgosint.collect",
            "tgosint.dedup",
            "tgosint.analyze",
            "tgosint.aggregate",
            "tgosint.report",
            "tgosint.report_pdf",
        ])
        self.assertEqual(stages[2][-1], "--confirm-full-run")

    def test_pipeline_can_skip_collection_and_limit_analysis(self):
        args = SimpleNamespace(skip_collect=True, dry_run=False, limit=20)

        stages = commands(args)

        self.assertEqual([stage[2] for stage in stages], [
            "tgosint.dedup",
            "tgosint.analyze",
            "tgosint.aggregate",
            "tgosint.report",
            "tgosint.report_pdf",
        ])
        self.assertEqual(stages[1][-2:], ["--limit", "20"])


class ProviderPayloadTests(unittest.TestCase):
    def test_unknown_and_duplicate_item_ids_are_ignored(self):
        first = {"item_id": "p1", "criticism_present": False}
        duplicate = {"item_id": "p1", "criticism_present": True}
        foreign = {"item_id": "other", "criticism_present": False}
        indexed = index_analyses(
            {"analyses": [first, duplicate, foreign]},
            {"p1", "p2"},
        )
        self.assertEqual(indexed, {"p1": first})

    @patch("tgosint.analyze.request_analysis")
    def test_missing_batch_item_is_retried_without_resending_saved_item(self, request):
        with tempfile.TemporaryDirectory() as temp_dir:
            conn = connect(Path(temp_dir) / "test.db")
            conn.execute("INSERT INTO channels(username) VALUES('a')")
            conn.executemany(
                "INSERT INTO posts(channel,msg_id,text) VALUES('a',?,?)",
                [(1, "Обычная новость номер один"), (2, "Обычная новость номер два")],
            )
            rows = conn.execute("SELECT * FROM posts ORDER BY msg_id").fetchall()
            first = response(criticism=False)
            first["item_id"] = "p1"
            second = response(criticism=False)
            second["item_id"] = "p2"
            request.side_effect = [
                {"analyses": [first]},
                {"analyses": [second]},
            ]
            cfg = settings()["analyze"]
            cfg["model"] = "test-model"
            cfg["max_retries"] = 1
            cfg["retry_seconds"] = 0
            items = [
                {"item_id": "p1", "row": rows[0]},
                {"item_id": "p2", "row": rows[1]},
            ]

            with redirect_stdout(io.StringIO()):
                done, missing = process_chunk(None, conn, cfg, items, "", "run")

            self.assertEqual((done, missing), (2, 0))
            self.assertEqual(request.call_count, 2)
            retried_items = request.call_args_list[1].args[2]
            self.assertEqual([item["item_id"] for item in retried_items], ["p2"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0], 2)
            conn.close()


class RunSafetyTests(unittest.TestCase):
    def test_full_run_requires_explicit_confirmation(self):
        args = SimpleNamespace(dry_run=False, limit=None, confirm_full_run=False)
        with self.assertRaises(SystemExit):
            validate_run_args(args)

    def test_limited_and_dry_runs_do_not_require_confirmation(self):
        validate_run_args(
            SimpleNamespace(dry_run=False, limit=30, confirm_full_run=False)
        )
        validate_run_args(
            SimpleNamespace(dry_run=True, limit=None, confirm_full_run=False)
        )


class DashboardTests(unittest.TestCase):
    def test_dashboard_reads_analysis_and_review_queue(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "test.db"
            conn = connect(path)
            conn.execute(
                "INSERT INTO channels(username,title) VALUES('a','Канал A')"
            )
            conn.execute(
                "INSERT INTO posts(channel,msg_id,text) VALUES('a',1,'Тестовый пост')"
            )
            conn.execute(
                """INSERT INTO labels(
                       channel,msg_id,run_id,criticism_present,post_origin,
                       classification_confidence,promotion_label,
                       promotion_subject_raw,promotion_reason,promotion_evidence_quote,
                       promotion_confidence,promotion_signals,valid,validation_errors,
                       review_status,review_reasons,raw_output,model,
                       prompt_version,labeled_at)
                   VALUES('a',1,'run',1,'own',0.6,'explicit_ad','Канал A',
                          'прямая маркировка','Тестовый пост',0.99,'["ad_marker"]',1,
                          '[]','pending',
                          '["low_confidence"]','{}','model','v1','2026-01-01')"""
            )
            conn.execute(
                """INSERT INTO criticism_events(
                       channel,msg_id,event_index,critic_raw,target_raw,target_type,
                       reason,source_voice,channel_relation,polarity,strength,
                       evidence_quote,confidence,techniques)
                   VALUES('a',1,0,'Канал A','объект','other','за ошибку','channel',
                          'endorses','critical',0.7,'Тестовый пост',0.6,'[]')"""
            )
            conn.commit()
            conn.close()

            analysis = load_analysis(path)
            review = load_review_queue(path=path)
            events = load_criticism_events(path=path)
            promotions = load_promotions(path=path)

            self.assertEqual(analysis["quality"]["pending_review"], 1)
            self.assertEqual(review[0]["review_reasons"], ["low_confidence"])
            self.assertEqual(review[0]["link"], "https://t.me/a/1")
            self.assertEqual(events[0]["critic_raw"], "Канал A")
            self.assertEqual(events[0]["reason"], "за ошибку")
            self.assertEqual(promotions[0]["promotion_label"], "explicit_ad")
            self.assertEqual(promotions[0]["promotion_signals"], ["ad_marker"])


class GoldWorkflowTests(unittest.TestCase):
    def test_sample_contains_80_random_and_20_hard_posts(self):
        labels = []
        events_by_post = {}
        for index in range(140):
            channel = f"ch{index % 7}"
            hard = index < 30
            row = {
                "channel": channel,
                "msg_id": index,
                "text": "Әкім сынға алынды" if hard else "Обычная новость",
                "post_origin": "forward" if hard else "own",
                "classification_confidence": 0.6 if hard else 0.95,
            }
            labels.append(row)
            events_by_post[(channel, index)] = []
        cfg = settings()
        selected = select_sample(labels, events_by_post, cfg)
        self.assertEqual(len(selected), 100)
        self.assertEqual(len({(row["channel"], row["msg_id"]) for row in selected}), 100)
        self.assertTrue(all(row["post_origin"] == "forward" for row in selected[-20:]))

    def test_perfect_gold_predictions_pass_acceptance(self):
        own_event = {
            "target_raw": "Правительство",
            "target_id": "government_kz",
            "source_voice": "channel",
            "channel_relation": "endorses",
            "evidence_quote": "провалило программу",
        }
        gold_items = {
            ("a", 1): {
                "channel": "a",
                "msg_id": 1,
                "text": "Правительство провалило программу",
                "language": "ru",
                "gold": {
                    "criticism_present": True,
                    "post_origin": "own",
                    "criticism_events": [own_event],
                },
            },
            ("a", 2): {
                "channel": "a",
                "msg_id": 2,
                "text": "Сегодня прошло заседание",
                "language": "ru",
                "gold": {
                    "criticism_present": False,
                    "post_origin": "own",
                    "criticism_events": [],
                },
            },
        }
        predictions = {
            ("a", 1): {
                "label": {"criticism_present": 1, "post_origin": "own"},
                "events": [own_event],
            },
            ("a", 2): {
                "label": {"criticism_present": 0, "post_origin": "own"},
                "events": [],
            },
        }
        result = evaluate(gold_items, predictions)
        self.assertTrue(result["ready"])
        self.assertEqual(result["quote_validity"], 1.0)


if __name__ == "__main__":
    unittest.main()
