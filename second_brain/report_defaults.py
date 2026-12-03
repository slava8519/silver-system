"""Built-in report formats available before a vault has any records or demo data."""


BUILTIN_TEMPLATES = {
    "weekly-direction": {
        "title": "Итоги недели по направлению",
        "audience": "Владелец направления и те, кому важно знать, что изменилось за неделю.",
        "guidance": (
            "Назовите направление и границы недели. Начните с самого существенного изменения. "
            "Сверьте датированные записи направления и связанных с ним работ, в том числе дел вне проектов. "
            "Для каждого результата поясните, что именно изменилось и чем это подтверждается. "
            "Если новостей мало, укажите, какие записи удалось проверить. "
            "Текущий статус без даты можно дать как контекст. Дату правки карточки нельзя считать датой события. "
            "В конце назовите открытый вопрос или уже согласованный следующий шаг, если он есть. "
            "Уберите пустые рубрики."
        ),
        "body": (
            "За [даты недели] в направлении «[название]» [главное изменение].\n\n"
            "## Что изменилось\n\n- [Результат или решение. Почему это важно для направления?]\n\n"
            "## Что дальше\n\n- [Какой вопрос остаётся открытым или какой следующий шаг согласован?]"
        ),
    },
    "one-on-one": {
        "title": "Подготовка к встрече 1:1",
        "audience": "Два собеседника, которые хотят обсудить общие дела, ожидания или нужную поддержку.",
        "guidance": (
            "Назовите собеседника и предложите ему начать с того, что важно для него. "
            "Если встречались раньше, вернитесь к одной существенной договорённости и уточните, "
            "что с тех пор изменилось. Для первой встречи начните с ожиданий от разговора. "
            "Опирайтесь на общие записи или конкретный эпизод совместной работы. "
            "Сформулируйте открытые вопросы, в которых собеседник может дать свою оценку и попросить о помощи. "
            "Личные наблюдения владельца оставьте за пределами общего текста и его источников. "
            "Завершите вопросом о том, что стоит согласовать вместе."
        ),
        "body": (
            "Встреча с [имя]. Предлагаю обсудить [тему].\n\n"
            "## С чего начнём\n\n- Что сейчас важнее всего обсудить?\n\n"
            "## Темы разговора\n\n- [Общая договорённость, ожидание от первой встречи или конкретный эпизод.] "
            "[Что хочется прояснить?]\n\n"
            "## Поддержка и следующие шаги\n\n- [Какую помощь можно предложить?]\n"
            "- О чём стоит договориться до следующей встречи?"
        ),
    },
    "topic-agenda": {
        "title": "Повестка созвона по теме",
        "audience": "Участники созвона, которым нужно разобраться в одном вопросе или принять решение.",
        "guidance": (
            "Сформулируйте заданную тему как вопрос, а затем назовите ожидаемый исход разговора. "
            "Подберите только те факты, материалы и варианты, которые помогут участникам с этим вопросом. "
            "Варианты и ограничения указывайте, когда они есть в источниках. Расположите вопросы так, "
            "чтобы ответ на предыдущий помогал обсуждать следующий. Если данных для решения мало, "
            "вынесите недостающее условие на обсуждение. "
            "Выделите, что участникам стоит прочитать заранее, если для этого есть материал. "
            "Оставьте выбор, исполнителя и срок открытыми до договорённости."
        ),
        "body": (
            "## [Какой вопрос обсуждаем?]\n\nК концу созвона хотим [ожидаемый результат].\n\n"
            "## Что уже известно\n\n- [Факт или ограничение, от которого зависит решение.]\n\n"
            "## Что обсудить\n\n1. [Что нужно прояснить сначала?]\n"
            "2. [Какой выбор или следующий шаг предстоит согласовать?]"
        ),
    },
    "team-digest": {
        "title": "Дайджест команды",
        "audience": "Коллеги и руководители, которым важно понимать результаты работы и ближайшие планы.",
        "guidance": (
            "Откройте выпуск одной фразой с периодом и главным результатом. Дайте каждой теме "
            "свой короткий заголовок. Сначала назовите, что изменилось для читателя. Добавьте "
            "измеримый эффект, если есть основание. При сравнении укажите единицы, условия и "
            "период измерения. Для частичной проверки сохраните фактическое окно наблюдения. "
            "Каждый самостоятельный следующий шаг начните с [ToDo] и поместите под его темой. "
            "Оставьте внутренние подробности в источниках. Сверьте рубрики с предыдущим выпуском "
            "и сохраните названия, которые закрепил владелец."
        ),
        "body": (
            "За [период] [главный результат для читателя].\n\n"
            "## [Название темы]\n\n"
            "- [Что изменилось и по каким данным это видно.]\n"
            "  - [ToDo] [Самостоятельный следующий шаг, если он согласован.]"
        ),
    },
    "meeting-agenda": {
        "title": "Повестка встречи",
        "audience": "Участники встречи, которые будут принимать решение или договариваться о следующем шаге.",
        "guidance": (
            "Сформулируйте, о чём участникам предстоит договориться. Соберите изменения со времени "
            "прошлой состоявшейся встречи. В разделе «Главное к встрече» оставьте факты, которые "
            "влияют на обсуждение. В разделе «Вопросы для решения» назовите тему, дайте короткий "
            "контекст и задайте конкретный вопрос. Один пункт списка — один тезис. Размещайте "
            "пояснения под темой. Для препятствия укажите наблюдаемый эффект и подтверждённую "
            "причину, если она известна. Помечайте предложение как предложение. Назовите "
            "ответственного и срок только при зафиксированной договорённости. Уберите исчерпанные темы."
        ),
        "body": (
            "Цель встречи — [о чём нужно договориться].\n\n"
            "## Главное к встрече\n\n"
            "- **[Тема]**\n  - [Что изменилось с предыдущей встречи.]\n\n"
            "## Вопросы для решения\n\n"
            "- **[Тема]**\n  - [Условие, от которого зависит выбор.]\n"
            "  - [Какой вопрос нужно решить на встрече?]"
        ),
    },
    "free-report": {
        "title": "Краткий отчёт",
        "audience": "Читатель, которому нужен ответ на конкретный вопрос.",
        "guidance": (
            "Начните с ответа на вопрос читателя. Приведите наблюдение, решение или замер, "
            "на который опирается вывод. Сохраните дату, единицы измерения и существенные "
            "условия. Если оснований мало, обозначьте границу вывода. При наличии договорённости "
            "закончите следующим шагом."
        ),
        "body": "[Ответ на вопрос читателя.]\n\n[Основание и существенные условия.]",
    },
    "meeting-summary": {
        "title": "Итоги встречи",
        "audience": "Участники встречи и те, кому предстоит выполнить договорённости.",
        "guidance": (
            "Начните с главного итога разговора. Сверьте его с записью встречи. "
            "Отделите принятые решения от предложений и вопросов, по которым участники разошлись. "
            "Для каждого согласованного действия укажите ожидаемый результат. "
            "Назовите ответственного и срок, только если их согласовали. "
            "Если решение отложено, поясните, что осталось выяснить. Уберите пустые разделы."
        ),
        "body": (
            "[Тема и дата встречи.] [К чему пришли участники?]\n\n"
            "## Что решили\n\n- [Решение и его существенные условия.]\n\n"
            "## Что делаем дальше\n\n- [Согласованное действие. Исполнитель и срок, если их назвали.]\n\n"
            "## Что осталось открытым\n\n- [Вопрос, по которому ещё нужна договорённость.]"
        ),
    },
    "decision-brief": {
        "title": "Записка для принятия решения",
        "audience": "Человек или группа, которым предстоит выбрать один из вариантов.",
        "guidance": (
            "Сформулируйте вопрос и назовите критерии, важные для этого выбора. "
            "Сравните доступные варианты в одинаковых условиях. Для каждого покажите выгоду и существенное ограничение. "
            "Объясните рекомендацию через критерий, который повлиял на выбор. Если сведений недостаточно, укажите, "
            "что может изменить рекомендацию. Раздел «Принятое решение» добавьте только после согласования. "
            "Укажите, что выбрали и чем это решение обосновали."
        ),
        "body": (
            "## [Что предстоит выбрать?]\n\n[Почему возник вопрос и по каким критериям выбираем.]\n\n"
            "## Варианты\n\n- **[Первый вариант].** [Выгода, ограничение и основание.]\n"
            "- **[Другой вариант].** [Сравнение по тем же критериям.]\n\n"
            "## Рекомендация\n\n[Какой вариант предпочтителен, почему и при каких условиях?]\n\n"
            "## Принятое решение\n\n[Согласованный выбор и его основание. Уберите раздел, если выбор ещё предстоит.]"
        ),
    },
    "test-results": {
        "title": "Результаты проверки",
        "audience": "Те, кому нужно понять, что показала проверка и где применим её результат.",
        "guidance": (
            "Начните с ответа на исходный вопрос. Укажите объект проверки, метод и условия, существенные для вывода. "
            "Если заранее был задан критерий успеха, сопоставьте его с наблюдением. "
            "Для чисел сохраните единицы, длительность и размер выборки, когда они известны. "
            "Отделите наблюдение от объяснения. Для единственной пробы или неполного прогона укажите, "
            "к какому случаю относится результат. Предложите следующую проверку, если она поможет снять неопределённость."
        ),
        "body": (
            "[Что хотели узнать и какой ответ дала проверка?]\n\n"
            "## Как проверяли\n\n[Объект, метод, условия и известный критерий.]\n\n"
            "## Что наблюдали\n\n[Замер или наблюдение. С чем его можно сравнить?]\n\n"
            "## Что можно заключить\n\n[Вывод, границы его применимости и при необходимости следующая проверка.]"
        ),
    },
    "project-status": {
        "title": "Статус проекта",
        "audience": "Участники проекта и те, кто может принять нужное решение или помочь с препятствием.",
        "guidance": (
            "Укажите проект, дату актуальности и ближайший ожидаемый результат. В первом выпуске опишите "
            "исходное положение. В следующих сверяйте изменения с предыдущим выпуском той же серии. "
            "Покажите, что уже выполнено и какое событие это подтверждает. Различайте согласованный срок, "
            "текущий прогноз и фактическую дату завершения. Если возникло препятствие, поясните, "
            "какому результату оно мешает. Раздел «Где нужна помощь» включайте, когда от читателя требуется "
            "конкретное действие. При отсутствии зафиксированного процента готовности опишите достигнутый результат словами."
        ),
        "body": (
            "[Название проекта.] На [дата актуальности] [положение дел и ближайший ожидаемый результат].\n\n"
            "## Ход работ\n\n- [Подтверждённый результат или существенное изменение.]\n\n"
            "## Ближайший шаг\n\n- [Что предстоит сделать? Какие даты известны и что они означают?]\n\n"
            "## Где нужна помощь\n\n- [Препятствие, его последствия и конкретный запрос, если он есть.]"
        ),
    },
    "retrospective": {
        "title": "Ретроспектива завершённой работы",
        "audience": "Те, кто завершил работу и хочет применить полученный опыт в следующий раз.",
        "guidance": (
            "Назовите завершённую работу и исходное ожидание. Сопоставьте его с тем, что произошло. "
            "Укажите, что помогло и что затруднило работу. Подкрепляйте объяснение конкретным эпизодом. "
            "Если причина остаётся гипотезой, обозначьте это. Назовите удачный приём, который стоит повторить, "
            "и выберите конкретное изменение для следующей попытки. Уточните, согласовано оно или пока предложено."
        ),
        "body": (
            "[Какую работу завершили и какой урок из неё вынесли?]\n\n"
            "## Чего ожидали и что получилось\n\n[Ожидание, наблюдаемый результат и существенное расхождение, если оно было.]\n\n"
            "## Что повлияло на результат\n\n[Конкретный эпизод. Что он помогает объяснить?]\n\n"
            "## Что возьмём в следующую работу\n\n- [Что стоит повторить?]\n"
            "- [Какое изменение предлагается или уже согласовано? Как проверить его пользу?]"
        ),
    },
}


BUILTIN_TEMPLATES_EN = {
    "weekly-direction": {
        "title": "Weekly area review",
        "audience": "The area owner and anyone who needs to know what changed this week.",
        "guidance": (
            "Name the area and the dates covered. Lead with the most significant change. Check dated records "
            "from the area and its work items, including work outside projects. For each outcome, explain "
            "what changed and cite the evidence. In a quiet week, say which records you checked. An undated "
            "status can provide context. Use the date of the event when known. A card's edit date alone "
            "does not establish when the event occurred. Close with an open question or an agreed next step "
            "if there is one. Omit empty sections."
        ),
        "body": (
            "During [dates], [main change] in [area].\n\n"
            "## What changed\n\n- [Outcome or decision. Why does it matter to this area?]\n\n"
            "## What comes next\n\n- [Which question is open, or which next step has been agreed?]"
        ),
    },
    "one-on-one": {
        "title": "One-on-one preparation (1:1)",
        "audience": "Two people meeting to discuss shared work, expectations or support.",
        "guidance": (
            "Name the person and invite them to start with what matters to them. If you have met before, "
            "revisit one important agreement and ask what has changed since then. For a first meeting, "
            "begin with each person's expectations. Use shared records or a specific episode from your work "
            "together. Ask open questions that give the other person room to offer their assessment and "
            "ask for help. Keep the owner's private observations out of both the shared text and its sources. "
            "End by asking what you would like to agree together."
        ),
        "body": (
            "Meeting with [name] to discuss [topic].\n\n"
            "## Where to start\n\n- What is most important for us to discuss today?\n\n"
            "## Topics\n\n- [A shared agreement, expectation for a first meeting or specific episode.] "
            "[What would you like to clarify?]\n\n"
            "## Support and next steps\n\n- [What help could we offer?]\n"
            "- What should we agree before our next meeting?"
        ),
    },
    "topic-agenda": {
        "title": "Topic discussion agenda",
        "audience": "People meeting to understand a specific question or make a decision about it.",
        "guidance": (
            "Turn the topic into a question and describe the outcome you want from the call. Select facts, "
            "materials and options that help participants answer that question. Include options and constraints "
            "when the sources support them. Order the questions so each answer helps with the next. If a "
            "decision depends on missing information, put that condition on the agenda. Identify any material "
            "participants should read beforehand. Leave the choice, owner and deadline open until agreed."
        ),
        "body": (
            "## [What question are we discussing?]\n\nBy the end of the call, we want to [outcome].\n\n"
            "## What we know\n\n- [A fact or constraint that affects the decision.]\n\n"
            "## Questions to discuss\n\n1. [What should we clarify first?]\n"
            "2. [Which choice or next step do we need to agree on?]"
        ),
    },
    "team-digest": {
        "title": "Team digest",
        "audience": "Colleagues and managers who need to know what the team achieved and what comes next.",
        "guidance": (
            "Open with one sentence naming the period and the main outcome. Give each topic a short heading. "
            "Say what changed for the reader, and quantify the effect when evidence supports it. For a comparison, "
            "give the units, conditions and measurement period. If a check covered only part of the period, "
            "state the actual observation window. Begin each separate agreed next step with [ToDo] and put it "
            "under the related topic. Leave internal details in the sources. Check the headings in the previous "
            "issue and keep the names the owner has established."
        ),
        "body": (
            "During [period], [main outcome for the reader].\n\n"
            "## [Topic]\n\n- [What changed and which evidence shows it?]\n"
            "  - [ToDo] [One agreed next step, if any.]"
        ),
    },
    "meeting-agenda": {
        "title": "Meeting agenda",
        "audience": "Meeting participants who need to make a decision or agree on the next step.",
        "guidance": (
            "State what participants need to agree. Gather changes since the last meeting that took place. "
            "Under Meeting highlights, keep the facts that affect the discussion. Under Decisions to make, "
            "name each topic, give brief context and ask a specific question. Use one point per bullet, with "
            "supporting details beneath it. For a blocker, describe its observed effect and its confirmed cause "
            "if known. Label proposals. Give an owner or deadline only when agreed. Remove resolved topics."
        ),
        "body": (
            "The meeting should settle [what we need to agree].\n\n"
            "## Meeting highlights\n\n- **[Topic]**\n  - [What has changed since the previous meeting?]\n\n"
            "## Decisions to make\n\n- **[Topic]**\n  - [A condition that affects the choice.]\n"
            "  - [What question should we decide at the meeting?]"
        ),
    },
    "free-report": {
        "title": "Brief report",
        "audience": "A reader who needs an answer to a specific question.",
        "guidance": (
            "Start with the answer to the reader's question. Give the observation, decision or measurement "
            "that supports it. Include the date, units and relevant conditions. If evidence is limited, state "
            "how far the conclusion applies. Close with the next step if one has been agreed."
        ),
        "body": "[Answer to the reader's question.]\n\n[Supporting evidence and relevant conditions.]",
    },
    "meeting-summary": {
        "title": "Meeting summary",
        "audience": "Meeting participants and the people who will act on their agreements.",
        "guidance": (
            "Lead with the main outcome and check it against the meeting record. Distinguish decisions from "
            "proposals and points of disagreement. For each agreed action, describe the expected result. "
            "Give an owner and due date only when agreed. For a deferred decision, identify what remains "
            "to be established. Omit empty sections."
        ),
        "body": (
            "[Meeting topic and date.] [What did the participants conclude?]\n\n"
            "## Decisions\n\n- [Decision and relevant conditions.]\n\n"
            "## Next steps\n\n- [Agreed action. Include the owner and due date when specified.]\n\n"
            "## Open questions\n\n- [A point on which agreement is still needed.]"
        ),
    },
    "decision-brief": {
        "title": "Decision brief",
        "audience": "The person or group choosing between alternatives.",
        "guidance": (
            "State the question and the criteria that matter to the choice. Compare the available options "
            "under the same conditions. Give a benefit and a significant limitation for each. Explain which "
            "criterion informed the recommendation. If evidence is incomplete, say what could change the "
            "recommendation. Add the Decision section once agreement has been reached. Record what was "
            "chosen and the reason for the choice."
        ),
        "body": (
            "## [What do we need to choose?]\n\n[Why the question arose and which criteria matter.]\n\n"
            "## Options\n\n- **[First option].** [Benefit, limitation and evidence.]\n"
            "- **[Another option].** [Comparison using the same criteria.]\n\n"
            "## Recommendation\n\n[Which option do you recommend, why, and under what conditions?]\n\n"
            "## Decision\n\n[Agreed choice and its basis. Omit this section until a choice is made.]"
        ),
    },
    "test-results": {
        "title": "Test results",
        "audience": "Readers who need to know what a check found and where the result applies.",
        "guidance": (
            "Answer the original question first. Identify what was tested, the method and the conditions that "
            "affect the conclusion. If a success criterion was set in advance, compare it with the observation. "
            "For numbers, preserve the units, duration and sample size when known. Distinguish observations "
            "from explanations. For a single sample or incomplete run, specify which case the result covers. "
            "Suggest a further check if it can resolve an uncertainty."
        ),
        "body": (
            "[What did we want to find out and what answer did the check provide?]\n\n"
            "## Method\n\n[What was tested, how, under which conditions and against which known criterion?]\n\n"
            "## Observations\n\n[Measurement or observation. What can we compare it with?]\n\n"
            "## Conclusion\n\n[What the evidence supports, where it applies and any next check.]"
        ),
    },
    "project-status": {
        "title": "Project status",
        "audience": "Project participants and people who can make a needed decision or help resolve a blocker.",
        "guidance": (
            "Name the project, the as-of date and the next expected outcome. For the first issue, describe "
            "the starting position. For later issues, check changes against the previous issue of the same "
            "series. Show what has been completed and which event confirms it. Distinguish the agreed due "
            "date, current forecast and confirmed completion date. For a blocker, say which outcome it affects. "
            "Include Help needed when the reader can take a specific action. If no progress percentage was "
            "recorded, describe the outcome in words."
        ),
        "body": (
            "[Project.] As of [date], [current position and next expected outcome].\n\n"
            "## Progress\n\n- [Confirmed outcome or material change.]\n\n"
            "## Next step\n\n- [What happens next? Which dates are known and what do they mean?]\n\n"
            "## Help needed\n\n- [Blocker, its impact and any specific request.]"
        ),
    },
    "retrospective": {
        "title": "Work retrospective",
        "audience": "People who completed the work and want to apply what they learned to their next attempt.",
        "guidance": (
            "Name the completed work and the original expectation. Compare it with what happened. Identify what "
            "helped and what made the work harder. Use a specific episode to support each explanation. If a cause "
            "remains a hypothesis, say so. Identify one practice worth repeating and a concrete change for the "
            "next attempt. State whether the change has been agreed or is still a proposal."
        ),
        "body": (
            "[What work did we complete and what did we learn?]\n\n"
            "## Expected and actual outcomes\n\n[Expectation, observed outcome and any significant difference.]\n\n"
            "## What affected the outcome\n\n[A specific episode. What does it help explain?]\n\n"
            "## What to carry forward\n\n- [What should we repeat?]\n"
            "- [Which change has been proposed or agreed, and how can we test its value?]"
        ),
    },
}
