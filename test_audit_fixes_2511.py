"""Регрессия по аудиту диалогов WhatsApp-бота от 25.11.2026 (переписки 11–25.11)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import test_reliability as reliability
from test_reliability import bot, completion, tool
import conversation_memory as memory
from dialog_policy import (CLIENT_DECLINE, BUSINESS_OFFER, HOUSEHOLD_REQUEST, detect_language,
                           language_unclear, reminder_offer, business_offer_reply)


def facts_after(*messages, facts=None):
    facts = dict(facts or {})
    for text, question in messages:
        memory.update_facts(facts, text, last_question=question)
    return facts


class DurationIsNotAge(unittest.TestCase):
    def test_years_of_chess_do_not_override_age(self):
        # Реальный диалог 18.11: «11» → «4 года на шахматы ходил в школе» → бот решил, что ребёнку 4.
        facts = facts_after(("11", "Сколько лет вашему ребёнку?"),
                            ("4 года на шахматы ходил в школе", ""),
                            ("3-4 разряд", ""), facts={"audience": "ребёнок"})
        self.assertEqual(facts["age"], "11")

    def test_plain_ages_still_parsed(self):
        self.assertEqual(facts_after(("8 лет умеет играть", "Сколько лет ученику?"),
                                     facts={"audience": "ребёнок"})["age"], "8")
        self.assertEqual(facts_after(("Сын 11 лет 4 разряд", ""))["age"], "11")
        self.assertEqual(facts_after(("2 года занимается", ""), facts={"age": "9"})["age"], "9")


class LanguageIsNotSwitchedByOneWord(unittest.TestCase):
    def test_russian_dialog_with_kazakh_names_or_typos_stays_russian(self):
        for text in ("Аркада и ңамал это жк?", "Здравствуйте, Әмір заболел. Справка будет.",
                     "Мұрат Ибраһим по каком",
                     "Хотела узнать у Ибраһима сегодня шахматы будут после английского?"):
            with self.subTest(text=text):
                self.assertEqual(detect_language(text, "ru"), "ru")
                self.assertFalse(language_unclear(text, "ru"))

    def test_real_kazakh_text_switches(self):
        self.assertEqual(detect_language("Балам 8де, ағылшынға жазайын деп едім", "ru"), "kk")
        self.assertEqual(detect_language("Сәлеметсіз бе", None), "kk")
        self.assertEqual(detect_language("Камал", "kk"), "kk")

    def test_explicit_choice_wins(self):
        self.assertEqual(detect_language("Можно на казахском?", "ru"), "kk")
        self.assertEqual(detect_language("Орысша жазыңызшы", "kk"), "ru")

    def test_short_kazakh_word_in_russian_dialog_asks_once(self):
        facts = {"language": "ru"}
        memory.update_facts(facts, "Қайда?")
        self.assertEqual(facts["language"], "ru")
        self.assertEqual(facts["language_check"], "pending")


class RegexRules(unittest.TestCase):
    def test_declines(self):
        for text in ("Нет", "Не надо", "Стойте еще не надо", "Нет, далеко", "нет спасибо", "Жоқ"):
            self.assertRegex(text, CLIENT_DECLINE)
        for text in ("Нет к сожалению. Живём рядом", "Нету мест?", "Хочу в Камал"):
            self.assertNotRegex(text, CLIENT_DECLINE)

    def test_business_offers(self):
        for text in ("Хотели сделать коммерческое предложение", "Смогли ли вы рассмотреть мое предложение?",
                     "Исх. письмо в №04-07-10_-8491 от 16.11.2026",
                     "Добрый день! ТОО «LinkSys» оказывает услуги по техническому обслуживанию"):
            self.assertRegex(text, BUSINESS_OFFER)
        for text in ("Хочу записать сына на шахматы", "Предлагаете пробный урок?", "Сколько стоит?"):
            self.assertNotRegex(text, BUSINESS_OFFER)

    def test_household_requests(self):
        for text in ("Лёва забыл игрушку свою (монстр с тремя головами). Можете отложить до пятницы",
                     "Он перешел на косымша", "это будет считаться как 2 раза в неделю",
                     "Здравствуйте, Әмір заболел. Справка будет."):
            self.assertRegex(text, HOUSEHOLD_REQUEST)
        for text in ("забыла спросить цену", "А по косымша можно?", "Сколько стоит?"):
            self.assertNotRegex(text, HOUSEHOLD_REQUEST)


class KnowledgeBase(unittest.TestCase):
    def test_prompt_facts(self):
        prompt = bot._SYSTEM_PROMPT_TEMPLATE
        self.assertIn("от 6 000", prompt)
        self.assertNotIn("7 000", prompt)
        self.assertIn("Ануар Мухтарович", prompt)
        self.assertIn("мастер ФИДЕ", prompt)
        self.assertIn("Аяулым Жумажановна — +7 778 104 8197", prompt)
        self.assertIn("по выходным", prompt)
        self.assertIn("Рыскулова 20", prompt)
        self.assertIn("отдельно для каждого ребёнка", prompt)

    def test_ryskulova_20_is_kekilbaev_binom(self):
        self.assertEqual(bot._guess_filial_from_text("По рыскулова 20"), 54673)
        self.assertIsNone(bot._guess_filial_from_text("живём на Рыскулова"))


class SiblingsGetSeparateCards(unittest.IsolatedAsyncioTestCase):
    async def lookup(self, name):
        users = [{"id": 1, "name": "Айдар Серикулы", "phone": "77001234567", "filials": [37754]}]
        response = httpx.Response(200, json={"users": users},
                                  request=httpx.Request("GET", "https://api.moyklass.com/v1/company/users"))
        with patch.object(bot.crm, "_get_headers", AsyncMock(return_value={"x-access-token": "t"})), \
             patch("httpx.AsyncClient.get", AsyncMock(return_value=response)):
            return await bot.crm.find_user_smart("77001234567", student_name=name)

    async def test_same_child_reuses_card(self):
        self.assertEqual((await self.lookup("Айдар"))["user"]["id"], 1)

    async def test_unknown_name_keeps_old_behaviour(self):
        self.assertEqual((await self.lookup("не указано"))["user"]["id"], 1)

    async def test_sibling_gets_new_card(self):
        self.assertIsNone(await self.lookup("Аружан"))


class DialogFlows(unittest.IsolatedAsyncioTestCase):
    enterContext = reliability.ReliabilityTests.enterContext
    setUp = reliability.ReliabilityTests.setUp
    asyncTearDown = reliability.ReliabilityTests.asyncTearDown
    queue = reliability.ReliabilityTests.queue

    def history(self, *bot_lines):
        bot.chat_history[self.chat] = [{"role": "system", "content": "test"}]
        for line in bot_lines:
            bot.chat_history[self.chat] += [{"role": "user", "content": "..."},
                                            {"role": "assistant", "content": line}]
        bot.conversation_facts[self.chat] = {"language": "ru", "audience": "ребёнок", "age": "11",
                                             "preference": "онлайн"}

    def sent(self):
        return [call.args[1] for call in self.send.await_args_list]

    async def test_decline_after_offer_asks_about_reminder_and_creates_no_lead(self):
        # Реальный диалог 19.11: «Хотите оформить заявку на онлайн-занятия?» → «Нет» → бот оформил заявку.
        self.history("Могу предложить занятия онлайн. Хотите оформить заявку на онлайн-занятия?")
        with patch.object(bot.crm, "create_lead", AsyncMock()) as create:
            self.queue("Нет")
            await bot.process_dialog(self.chat)
            create.assert_not_awaited()
        self.ai.assert_not_awaited()
        self.assertEqual(self.sent()[-1], reminder_offer("ru"))

        self.queue("Да, напомните")
        with patch.object(bot, "_ensure_manager_callback", AsyncMock(return_value=True)):
            await bot.process_dialog(self.chat)
        self.assertIn("напишем вам позже", self.sent()[-1])
        self.assertNotIn(self.chat, bot.followup_blocked)

    async def test_decline_reminder_blocks_followups(self):
        self.history("Хотите оформить заявку?")
        self.queue("Не надо")
        await bot.process_dialog(self.chat)
        self.queue("Нет")
        await bot.process_dialog(self.chat)
        self.assertIn("не буду беспокоить", self.sent()[-1])
        self.assertIn(self.chat, bot.followup_blocked)

    async def test_model_tool_call_after_plain_no_is_refused(self):
        self.history("Ваш ребёнок учится в BINOM?")
        self.ai.side_effect = [completion(calls=[tool("register_client_request", {
                                   "client_name": "не указано", "client_phone": "77001234567",
                                   "client_age": "11", "experience": "4 разряд", "preference": "онлайн"})]),
                               completion("Хорошо, если решите — пишите.")]
        with patch.object(bot.crm, "create_lead", AsyncMock()) as create:
            self.queue("Нет")
            await bot.process_dialog(self.chat)
            create.assert_not_awaited()

    async def test_business_offer_goes_to_owner_once(self):
        bot.chat_history[self.chat] = [{"role": "system", "content": "test"}]
        self.queue("Хотели сделать коммерческое предложение насчет гончарного мастер класса")
        await bot.process_dialog(self.chat)
        self.ai.assert_not_awaited()
        owner = bot.phone_to_chat_id(bot.OWNER_PHONE)
        targets = [call.args[0] for call in self.send.await_args_list]
        self.assertIn(owner, targets)
        self.assertEqual(self.sent()[-1], business_offer_reply("ru"))
        replies = len([t for t in targets if t == self.chat])
        self.queue("Хотели предложить вам мастер-класс для детей")
        await bot.process_dialog(self.chat)
        self.assertEqual(len([c for c in self.send.await_args_list if c.args[0] == self.chat]), replies)
        self.ai.assert_not_awaited()

    async def test_household_request_goes_to_manager(self):
        bot.chat_history[self.chat] = [{"role": "system", "content": "test"},
                                       {"role": "user", "content": "Здравствуйте!"},
                                       {"role": "assistant", "content": "Здравствуйте. Для кого рассматриваете обучение?"}]
        with patch.object(bot, "_ensure_manager_callback", AsyncMock(return_value=True)) as callback:
            self.queue("Лёва забыл игрушку свою (монстр с тремя головами). Можете отложить до пятницы")
            await bot.process_dialog(self.chat)
            callback.assert_awaited_once()
        self.ai.assert_not_awaited()
        self.assertIn("передала ваше сообщение управляющему", self.sent()[-1])
        self.assertNotIn("сколько лет", self.sent()[-1].lower())

    def test_repeated_cta_removed_while_client_asks_questions(self):
        self.history("Если разряда нет — 30 000 тг в месяц. Хотите оформить заявку? Как вас зовут?")
        answer = bot._drop_repeated_ctas(
            self.chat, "Занятия утром, днём и вечером. Хотите оформить заявку? Как вас зовут?", "Время можно занятий?")
        self.assertEqual(answer, "Занятия утром, днём и вечером.")
        # Клиент не задаёт вопрос (например, называет филиал) — ответ не трогаем.
        self.assertIn("Как вас зовут?", bot._drop_repeated_ctas(self.chat, "Отлично. Как вас зовут?", "Камал"))

    async def test_language_question_added_once(self):
        self.history("Здравствуйте. Чем могу помочь?")
        self.ai.side_effect = [completion("Наши академии: Аркада и Камал."), completion("Хорошо.")]
        self.queue("Қайда?")
        await bot.process_dialog(self.chat)
        self.assertIn("на русском или на казахском", self.sent()[-1])
        self.queue("Сколько стоит?")
        await bot.process_dialog(self.chat)
        self.assertNotIn("на русском или на казахском", self.sent()[-1])


class ParentContactOverride(unittest.TestCase):
    """04.12.2026: родителям вместо номера Рамазана даётся номер Александра."""

    def test_ramazan_replaced_with_aleksandr(self):
        for raw in ('+7 708 174 7426', '87081747426', '7081747426', '+77081747426'):
            self.assertEqual(bot.client_facing_trainer_phone(raw), '+7 700 310 5439')

    def test_other_trainers_untouched(self):
        self.assertEqual(bot.client_facing_trainer_phone('+7 702 561 3672'), '+7 702 561 3672')
        self.assertEqual(bot.client_facing_trainer_phone(''), '')

    def test_missed_message_uses_aleksandr(self):
        import attendance_monitor
        msg = attendance_monitor.format_missed_message(bot.client_facing_trainer_phone('+7 708 174 7426'))
        self.assertIn('+7 700 310 5439', msg)
        self.assertNotIn('708 174', msg)
        msg2 = bot.build_notification_message(
            'user_consecutive_visit_missed_2',
            {'trainer_phone': bot.client_facing_trainer_phone('+7 708 174 7426')})
        self.assertIn('+7 700 310 5439', msg2)


if __name__ == "__main__":
    unittest.main()
