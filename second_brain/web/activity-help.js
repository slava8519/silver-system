import {uiText} from "./workspace-language.js";
import {el, link, node} from "./shared/dom.js";

// These four rows illustrate the same workshop used in examples/project_activity_vault.py.
const workshop = [
  {title: uiText("Описать рабочие места"), months: uiText("февраль — март"), start: 2, end: 3},
  {title: uiText("Промаркировать ячейки выдачи"), months: uiText("октябрь"), start: 10, end: 10, quarter: true},
  {title: uiText("Проверить выдачу в вечернюю смену"), months: uiText("ноябрь — декабрь"), start: 11, end: 12, quarter: true},
  {title: uiText("Подготовить итоговую схему мастерской"), months: uiText("декабрь"), start: 12, end: 12}
];

function dlRow(termParts, definition) {
  return el("div", null, el("dt", null, ...termParts), el("dd", null, definition));
}

export function activityHelp(params) {
  const filters = new URLSearchParams();
  for (const key of ["view", "q", "direction", "page"]) {
    if (params.get(key)) filters.set(key, params.get(key));
  }
  const backHref = filters.size ? "#activity?" + filters : "#activity";
  const backLink = link(uiText("← К проектам и планам"), backHref, "back-link");

  const list = node("ul", "guide-timeline");
  const status = el("p", {className: "guide-selection", role: "status"});

  const radioProject = el("input", {type: "radio", name: "workshop-view", value: "project", checked: true});
  const radioPlan = el("input", {type: "radio", name: "workshop-view", value: "plan"});
  const fieldset = el("fieldset", null,
    el("legend", {className: "sr-only", text: uiText("Какие работы показать в примере")}),
    el("label", null, radioProject, node("span", "", uiText("Гант проекта"))),
    el("label", null, radioPlan, node("span", "", uiText("Гант квартала")))
  );

  const page = el("article", {className: "activity-guide"},
    backLink,
    el("header", null,
      el("h1", {text: uiText("Как устроена проектная деятельность")}),
      el("p", {text: uiText("Проект объединяет работы ради конкретного результата. План собирает то, чем вы решили заняться за период или к событию. В одном плане могут встретиться работы нескольких проектов и самостоятельные задачи.")})
    ),
    el("figure", {className: "activity-map"},
      el("figcaption", null, el("h2", {text: uiText("Что попадает в Гант")})),
      el("div", {className: "guide-route"},
        el("strong", {className: "guide-origin", text: uiText("Проект")}),
        el("span", {className: "guide-arrow", "aria-hidden": "true"}),
        el("div", {className: "guide-path"},
          el("b", {text: uiText("Все работы проекта")}),
          el("small", {text: uiText("Задачи и вехи с этим проектом в карточке")})
        ),
        el("span", {className: "guide-arrow", "aria-hidden": "true"}),
        el("strong", {className: "guide-destination", text: uiText("Гант проекта")})
      ),
      el("div", {className: "guide-route"},
        el("strong", {className: "guide-origin", text: uiText("План")}),
        el("span", {className: "guide-arrow", "aria-hidden": "true"}),
        el("div", {className: "guide-path"},
          el("div", null, el("b", {text: uiText("Работы, выбранные напрямую")})),
          el("div", null,
            el("b", {text: uiText("Работы по OKR")}),
            el("small", {text: uiText("Цель → ключевой результат → связанные работы")})
          )
        ),
        el("span", {className: "guide-arrow", "aria-hidden": "true"}),
        el("strong", {className: "guide-destination", text: uiText("Гант плана")})
      ),
      el("p", {text: uiText("Одна работа может входить в несколько планов. В каждом она учитывается один раз. Гант показывает сроки и зависимости, а доска OKR — цели, критерии и замеры ключевых результатов.")})
    ),
    el("section", {className: "guide-links"},
      el("h2", {text: uiText("Почему проект виден в плане")}),
      el("dl", null,
        dlRow([uiText("Проект"), " ", node("span", "guide-relation", "→"), " ", uiText("План")],
          uiText("Вы включили проект в план. Работы для Ганта можно выбрать позже.")),
        dlRow([uiText("Работа проекта"), " ", node("span", "guide-relation", "→"), " ", uiText("План")],
          uiText("Выбрана задача или веха проекта. Она видна на Ганте периода и на Ганте проекта.")),
        dlRow([uiText("Проект"), " ", node("span", "guide-relation", "→"), " ", uiText("Ключевой результат")],
          uiText("Проект указан в КР как контекст. Его карточка даёт материалы для оценки результата. Работы для этого КР выбирают отдельно."))
      )
    ),
    el("section", {className: "guide-example"},
      el("h2", {text: uiText("Один проект в двух Гантах")}),
      el("p", {text: uiText("Учебный пример «Обновление мастерской». Сравните весь год с работами, которые вошли в IV квартал.")}),
      fieldset,
      status,
      el("div", {className: "guide-quarter-axis", "aria-hidden": "true"},
        node("span", "", uiText("I кв.")),
        node("span", "", uiText("II кв.")),
        node("span", "", uiText("III кв.")),
        node("span", "", uiText("IV кв."))
      ),
      list
    ),
    el("section", {className: "guide-changes"},
      el("h2", {text: uiText("Где сохраняются изменения")}),
      el("p", {text: uiText("Решение включить проект и выбор его работ сохраняются в карточке плана. Срок и прогноз живут в карточке работы и видны во всех активных планах с этой работой. Закрытый план хранит снимок на момент закрытия.")}),
      el("p", {text: uiText("После ручной правки в вебе попросите в чате «Разбери ручные правки плана». Codex прочитает изменения, сверит их с записями и отметит обработанные.")})
    )
  );

  function draw(quarter) {
    list.replaceChildren();
    status.textContent = quarter
      ? uiText("2 работы для КР «Сократить время поиска инструмента»")
      : uiText("4 работы годового проекта");
    for (const work of workshop.filter(row => !quarter || row.quarter)) {
      const bar = node("i");
      bar.style.gridColumn = work.start + " / " + (work.end + 1);
      const track = el("span", {className: "guide-track", "aria-hidden": "true"}, bar);
      const row = el("li", null, node("span", "", work.title), node("small", "", work.months), track);
      list.append(row);
    }
  }
  fieldset.addEventListener("change", event => draw(event.target.value === "plan"));
  draw(false);
  return page;
}
