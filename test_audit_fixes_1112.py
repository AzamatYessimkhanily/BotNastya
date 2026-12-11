"""Регрессия по аудиту диалогов WhatsApp-бота от 11.12.2026 (переписки 30.11–11.12)."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import test_reliability as reliability
from test_reliability import bot, completion
import attendance_monitor
import teacher_reminders as reminders
from dialog_policy import (group_price_level, group_price_directive, qualification_directive,
                           child_lesson_options, language_unclear)


class PriceDependsOnlyOnRank(unittest.TestCase):
    """Данияр 11.12: до 18 лет цена зависит только от уровня, не от возраста."""

    def test_levels(self):
        self.assertEqual(group_price_level(''), ('30 000', '1'))
        self.assertEqual(group_price_level('есть опыт'), ('30 000', '1'))
        self.assertEqual(group_price_level('ходы знает'), ('30 000', '1'))
        self.assertEqual(group_price_level('4 разряд'), ('30 000', '1'))
        self.assertEqual(group_price_level('5 разряд'), ('30 000', '1'))
        self.assertEqual(group_price_level('3 разряд'), ('35 000', '1,5'))
        self.assertEqual(group_price_level('3-й разряд'), ('35 000', '1,5'))
        self.assertEqual(group_price_level('2 разряд'), ('40 000', '2'))
        self.assertEqual(group_price_level('1 разряд'), ('40 000', '2'))
        self.assertEqual(group_price_level('КМС'), ('40 000', '2'))

    def test_teen_with_experience_but_no_rank_gets_30000(self):
        # Реальные диалоги 04.12 и 10.12: 14 и 16 лет «с опытом» -> бот назвал 35 000.
        for age in ('14', '15', '16'):
            directive = qualification_directive({'age': age, 'experience': 'есть опыт'})
            self.assertIn('30 000', directive)
            self.assertIn('Не называй 35 000', directive)

    def test_rank_three_gets_35000(self):
        directive = qualification_directive({'age': '12', 'experience': '3 разряд'})
        self.assertIn('35 000 тг/месяц, 3 раза в неделю по 1,5', directive)

    def test_rank_two_gets_40000_two_hours(self):
        directive = group_price_directive({'experience': '2 разряд'})
        self.assertIn('40 000 тг/месяц, 3 раза в неделю по 2', directive)

    def test_fallback_names_base_price_when_level_unclear(self):
        # 05.12: «кишкене мектепте айналысқан» + «бағасы қанша» -> бот не назвал цену группы.
        text = child_lesson_options({'language': 'kk', 'experience': 'кишкене мектепте айналысқан'})
        self.assertIn('30 000', text)

    def test_prompt_states_rule(self):
        self.assertIn('ВОЗРАСТ НА ЦЕНУ НЕ ВЛИЯЕТ', bot.SYSTEM_PROMPT)
        self.assertNotIn('(от 40 000 тг/мес)', bot.SYSTEM_PROMPT)
        self.assertNotIn('по цене от 40 000', bot.SYSTEM_PROMPT)


class LanguageQuestionOnlyWhenNeeded(unittest.TestCase):
    def test_courtesy_words_do_not_trigger_language_question(self):
        for text in ('Рахмет. Жду', 'Рақмет', 'жақсы', 'Иә'):
            self.assertFalse(language_unclear(text, 'ru'), text)

    def test_real_kazakh_phrase_still_triggers(self):
        self.assertTrue(language_unclear('Балам неше жаста болу керек', 'ru'))


class MissedLessonReplies(unittest.TestCase):
    def setUp(self):
        self.chat = '77000000001@c.us'
        bot.chat_history[self.chat] = [
            {'role': 'assistant', 'content': 'Ученик не пришёл на урок или тренер не отметил посещение. '
                                             'Свяжитесь с тренером +7 700 000 0000'}]

    def tearDown(self):
        bot.chat_history.pop(self.chat, None)

    def is_ack(self, text):
        return (bool(bot._MISSED_LESSON_ACK_RE.search(text))
                and not bot.has_question(text)
                and not bot._MISSED_LESSON_COMPLAINT_RE.search(text))

    def test_real_ack_replies(self):
        self.assertTrue(bot._last_notice_was_missed_lesson(self.chat))
        for text in ('Здравствуйте! Сейчас будет', 'Кәзір', 'Бара жатыр', '5 минутта болады',
                     'Здравствуйте пришел. Отправили.', 'Опаздываем на 10 минут', 'Уже на уроке'):
            self.assertTrue(self.is_ack(text), text)

    def test_complaints_and_absence_go_to_human(self):
        for text in ('Мой сын ходит каждую пятницу, только не в 9:00, а 10:00. Почему вы мне каждый раз '
                     'отправляете это сообщение?', 'Он не пришёл, не сможет сегодня', 'Не был на уроке'):
            self.assertFalse(self.is_ack(text), text)

    def test_sick_detected(self):
        for text in ('Она болеет', 'Вызывали скорую', 'Ауырып қалды'):
            self.assertTrue(bot._MISSED_LESSON_SICK_RE.search(text), text)

    def test_reply_language(self):
        self.assertIn('Рақмет', bot._missed_lesson_ack_reply('Бара жатыр'))
        self.assertIn('Спасибо', bot._missed_lesson_ack_reply('Сейчас будет'))


class SickPauseSuppressesMissedNotice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = patch.object(attendance_monitor, 'ATTENDANCE_STATE_FILE',
                                  os.path.join(self.tmp.name, 'state.json'))
        self.patch.start()
        attendance_monitor._paused_until.clear()

    def tearDown(self):
        self.patch.stop()
        attendance_monitor._paused_until.clear()
        self.tmp.cleanup()

    def test_pause_and_persist(self):
        attendance_monitor.pause_missed_notifications('77011234567')
        self.assertTrue(attendance_monitor.missed_notifications_paused('+7 701 123 4567'))
        self.assertTrue(attendance_monitor.missed_notifications_paused('87011234567'))
        attendance_monitor._paused_until.clear()
        attendance_monitor._load_state()
        self.assertTrue(attendance_monitor.missed_notifications_paused('77011234567'))

    def test_pause_expires(self):
        attendance_monitor._paused_until['77011234567'] = time.time() - 1
        self.assertFalse(attendance_monitor.missed_notifications_paused('77011234567'))

    def test_default_delay_is_45_minutes(self):
        if 'ATTENDANCE_UNMARKED_AFTER_MIN' not in os.environ:
            self.assertEqual(attendance_monitor.ATTENDANCE_UNMARKED_AFTER_MIN, 45)


class TeacherReminderOncePerPhone(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = reminders.ReminderStore(Path(self.tmp.name) / 'teachers.sqlite3')

    def tearDown(self):
        self.tmp.cleanup()

    def test_parallel_lessons_same_teacher_get_one_message(self):
        due = 1_800_000_000.0
        self.assertTrue(self.store.claim(1, 10, '77025613672', due, due))
        self.store.finish(1, 10, {'state': 'accepted'}, due)
        self.assertFalse(self.store.claim(2, 10, '77025613672', due, due))
        self.assertFalse(self.store.claim(3, 10, '77025613672', due + 600, due + 600))

    def test_next_hour_lesson_gets_own_reminder(self):
        due = 1_800_000_000.0
        self.assertTrue(self.store.claim(1, 10, '77025613672', due, due))
        self.store.finish(1, 10, {'state': 'accepted'}, due)
        self.assertTrue(self.store.claim(2, 10, '77025613672', due + 3600, due + 3600))

    def test_failed_send_does_not_block_other_lesson(self):
        due = 1_800_000_000.0
        self.assertTrue(self.store.claim(1, 10, '77025613672', due, due))
        self.store.finish(1, 10, {'state': 'failed'}, due)
        self.assertTrue(self.store.claim(2, 10, '77025613672', due, due))


class FarewellAndTrialTime(unittest.TestCase):
    def setUp(self):
        self.chat = '77000000002@c.us'

    def tearDown(self):
        bot.chat_history.pop(self.chat, None)

    def test_second_farewell_suppressed(self):
        bot.chat_history[self.chat] = [
            {'role': 'assistant', 'content': 'Хорошо, если будут вопросы — пишите в любое время, всегда рада помочь.'}]
        self.assertTrue(bot._is_repeated_farewell(self.chat, 'Если будут вопросы — пишите в любое время, всегда рада помочь.'))

    def test_farewell_after_real_answer_is_sent(self):
        bot.chat_history[self.chat] = [{'role': 'assistant', 'content': 'Заявку оформила. Управляющий свяжется с вами.'}]
        self.assertFalse(bot._is_repeated_farewell(self.chat, 'Если будут вопросы — пишите в любое время.'))

    def test_trial_time_detected(self):
        for text in ('Мы можем завтра к 12 ч', 'Можем прийти в субботу', 'Ертең келуге болады ма',
                     'На пробный можем сегодня после обеда'):
            self.assertTrue(bot._TRIAL_TIME_RE.search(text), text)
        for text in ('Когда можно придти на пробный урок?', 'Рахмет. Жду', 'Сколько стоит'):
            self.assertFalse(bot._TRIAL_TIME_RE.search(text), text)


class OnlineLeadsGoToErkezhan(unittest.TestCase):
    """Данияр 11.12: онлайн-заявки ведёт Еркежан Маратовна."""

    def test_online_routing(self):
        self.assertEqual(bot._new_lead_recipients(50847), [("Еркежан Маратовна", "+7 702 561 3672")])
        self.assertEqual(bot._new_lead_recipients(None, "online"), [("Еркежан Маратовна", "+7 702 561 3672")])
        self.assertEqual(bot.BRANCH_PHONES[50847], "+7 702 561 3672")

    def test_school_clubs_stay_with_aigerim(self):
        self.assertEqual(bot._new_lead_recipients(54648), [("Айгерим Аманжолқызы", "+7 775 254 2671")])


class AuditDialogIntegration(unittest.IsolatedAsyncioTestCase):
    enterContext = reliability.ReliabilityTests.enterContext
    setUp = reliability.ReliabilityTests.setUp
    asyncTearDown = reliability.ReliabilityTests.asyncTearDown
    queue = reliability.ReliabilityTests.queue

    async def test_arrival_reply_does_not_notify_manager(self):
        for text in ('Здравствуйте! Сейчас будет', 'Пришёл', 'Бара жатыр'):
            bot.record_crm_notification_in_history(self.chat, 'Ученик не пришёл на урок.')
            self.queue(text)
            with patch.object(bot.crm, 'notify_client_callback_request', AsyncMock()) as callback:
                await bot.process_dialog(self.chat)
            callback.assert_not_awaited()
        self.ai.assert_not_awaited()
        self.assertEqual(self.send.await_count, 3)

    async def test_sickness_reply_persists_pause(self):
        bot.record_crm_notification_in_history(self.chat, 'Ученик не пришёл на урок.')
        self.ai.side_effect = [completion('Желаем скорейшего выздоровления.')]
        self.queue('Она болеет')
        with patch.object(bot, '_ensure_manager_callback', AsyncMock(return_value=True)):
            await bot.process_dialog(self.chat)
        self.assertTrue(attendance_monitor.missed_notifications_paused(self.chat.split('@')[0]))
        attendance_monitor._paused_until.clear()
        attendance_monitor._load_state()
        self.assertTrue(attendance_monitor.missed_notifications_paused(self.chat.split('@')[0]))
        attendance_monitor._paused_until.clear()

    async def test_trial_time_updates_bypass_recent_callback_but_same_text_does_not(self):
        bot.session_registered_leads.add(self.chat)
        bot.session_manager_notified[self.chat] = time.time()
        bot.client_dossiers[self.chat] = {'name': 'Тест', 'filial_id': 50847}
        self.ai.side_effect = lambda **kwargs: completion('Управляющий подтвердит время.')
        with patch.object(bot.crm, 'notify_client_callback_request',
                          AsyncMock(return_value='MGR_PHONE=77025613672')) as callback:
            for text in ('Можем завтра к 12', 'Можем завтра к 12', 'Можем завтра к 14'):
                self.queue(text)
                await bot.process_dialog(self.chat)
            self.assertEqual(callback.await_count, 2)
            self.assertIn('к 12', callback.await_args_list[0].kwargs['reason'])
            self.assertIn('к 14', callback.await_args_list[1].kwargs['reason'])
            self.assertEqual(callback.await_args_list[0].kwargs['filial_id'], 50847)

    async def test_failed_trial_notification_can_retry(self):
        bot.session_registered_leads.add(self.chat)
        bot.client_dossiers[self.chat] = {'name': 'Тест', 'filial_id': 50847}
        self.ai.side_effect = lambda **kwargs: completion('Время нужно согласовать с управляющим.')
        with patch.object(bot.crm, 'notify_client_callback_request',
                          AsyncMock(side_effect=['Не отправлено', 'MGR_PHONE=77025613672'])) as callback:
            self.queue('Можем завтра к 12')
            await bot.process_dialog(self.chat)
            self.assertNotIn('trial_time_notified', bot.conversation_facts[self.chat])
            self.queue('Можем завтра к 12')
            await bot.process_dialog(self.chat)
            self.assertEqual(callback.await_count, 2)
            self.assertIn('trial_time_notified', bot.conversation_facts[self.chat])

    async def test_ordinary_callback_still_deduplicated(self):
        bot.session_manager_notified[self.chat] = time.time()
        with patch.object(bot.crm, 'notify_client_callback_request', AsyncMock()) as callback:
            await bot._ensure_manager_callback(self.chat, 'Свяжитесь с клиентом')
        callback.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
