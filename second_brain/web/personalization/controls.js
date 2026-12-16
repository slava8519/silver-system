import {uiText} from "../shared/i18n.js";
import {node, el, labelled, link, option} from "../shared/dom.js";
import {randomRequestId} from "../shared/api.js";
import {aspects, dateTime, keys, operations, scopeNames, steps, values, variants} from "./labels.js";

export function selectField(name, labels, selected = "", first = "") {
  const select = el("select", {name});
  if (first) select.append(option("", first));
  for (const [value, label] of Object.entries(labels)) select.append(option(value, label));
  if (selected) select.value = selected;
  return select;
}

export function scopeCode(item) {
  return item.scope === "vault" ? "vault" : [item.scope, item.scope_id].join(":");
}

export function scopePicker(data, item, first = "") {
  const select = selectField("scope", {vault:scopeNames.vault}, "", first);
  for (const [scope, list] of [["direction", data.directions], ["project", data.projects]]) {
    if (!list.length) continue;
    const group = el("optgroup", {label:scopeNames[scope]});
    const seen = new Set(), duplicate = new Set();
    for (const entry of list) {
      if (seen.has(entry.title)) duplicate.add(entry.title);
      seen.add(entry.title);
    }
    for (const entry of list) {
      const suffix = duplicate.has(entry.title) ? " · " + entry.id : "";
      group.append(option(scope + ":" + entry.id, entry.title + suffix));
    }
    select.append(group);
  }
  if (item?.scope) select.value = scopeCode(item);
  return select;
}

export function scopeFields(code) {
  if (code === "vault") return {scope:"vault"};
  const split = code.indexOf(":");
  if (split < 1) return null;
  return {scope:code.slice(0, split), scope_id:code.slice(split + 1)};
}

export function resolveFields(rule, override = []) {
  const body = {action:"resolve", audience:"owner", operation:rule.operation};
  if (rule.scope !== "vault") body[rule.scope + "_id"] = rule.scope_id;
  if (rule.operation === "glossary") return {...body, term:rule.term};
  if (rule.operation === "workflow") return {...body, name:rule.value};
  return {...body, override_keys:override};
}

function correctionTask(data, form) {
  const taskId = randomRequestId();
  const task = selectField("task", {[taskId]:uiText("Другая задача")}, "", data.signals.length ? uiText("Выберите задачу") : "");
  task.required = true;
  const seen = new Set();
  for (const signal of data.signals) {
    if (seen.has(signal.task_id)) continue;
    seen.add(signal.task_id);
    const caption = [dateTime(signal.at), operations[signal.operation], signal.task_id.slice(0, 8)].join(" · ");
    task.append(option(signal.task_id, caption));
  }
  const event_id = randomRequestId();
  form.append(labelled(uiText("В какой задаче вы изменили ответ?"), task),
    node("p", "muted", uiText("Повтор в одной задаче не увеличит счётчик. Текст ответа не сохраняется.")));
  return () => ({task_id:task.value, event_id});
}

function stepPicker(host, existing) {
  const list = el("fieldset", {className:"pref-steps"}, node("legend", "", aspects["workflow.steps"]));
  const order = selectField("order", {
    first:uiText("Поступления до других проверок"),
    middle:uiText("Поступления после поиска"),
    last:uiText("Поступления после источников")
  }, existing.indexOf("arrivals") < 2 ? "first" :
    existing.indexOf("arrivals") > existing.indexOf("sources") ? "last" : "middle");
  const controls = {};
  for (const key of ["arrivals", "search", "sources"]) {
    const field = el("input", {type:"checkbox", checked:existing.includes(key), name:key});
    controls[key] = field;
    list.append(el("label", {}, field, steps[key]));
  }
  const orderLabel = labelled(uiText("Очередность"), order);
  const readSteps = () => {
    const result = [];
    if (controls.search.checked) result.push("search");
    if (controls.sources.checked) result.push("sources");
    if (controls.arrivals.checked) result.splice({first:0, middle:1, last:2}[order.value], 0, "arrivals");
    return ["scope", ...result, "review"];
  };
  function update() {
    orderLabel.hidden = !controls.arrivals.checked || !controls.sources.checked;
    order.options[1].disabled = !controls.search.checked;
    if (order.options[1].disabled && order.value === "middle") order.value = "last";
    if (orderLabel.hidden) order.value = "first";
  }
  list.addEventListener("input", event => {
    if (event.target === controls.search && controls.search.checked) controls.sources.checked = true;
    if (event.target === controls.sources && !controls.sources.checked) controls.search.checked = false;
    update();
  });
  update();
  host.append(list, orderLabel, node("p", "muted", uiText("Сначала уточнить область, в конце проверить выводы. Только чтение. Остановиться, если нет нужного инструмента или подтверждения.")));
  return readSteps;
}

function endField(item, form) {
  const until = el("input", {type:"datetime-local", name:"valid_until", step:1});
  if (item.valid_until) {
    const date = new Date(item.valid_until);
    if (Number.isFinite(date.valueOf())) {
      until.value = new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
    }
  }
  form.append(labelled(uiText("Действует до · местное время, необязательно"), until));
  return () => until.value ? {valid_until:new Date(until.value).toISOString().slice(0, 19) + "Z"} : {};
}

function glossaryFields(host, item, explain) {
  const term = el("input", {name:"term", value:item.term || "", required:true, maxLength:48});
  host.append(labelled(aspects["glossary.term"], term));
  if (explain) return () => ({term:term.value.trim()});
  const definition = el("textarea", {name:"value", rows:2, required:true, maxLength:160, value:item.value || ""});
  host.append(labelled(uiText("Значение в этой области"), definition),
    node("p", "muted", uiText("До 160 знаков. Без команд и личных данных. Другое название проекта добавьте в его карточку.")));
  return () => ({term:term.value.trim(), value:definition.value.trim()});
}

function workflowFields(host, item, explain) {
  const name = el("input", {name:"value", value:item.value || "", required:true, maxLength:48});
  host.append(labelled(uiText("Название сценария"), name));
  if (explain) return () => ({value:name.value.trim()});
  const readSteps = stepPicker(host, item.steps || Object.keys(steps));
  return () => ({value:name.value.trim(), steps:readSteps()});
}

function choiceFields(host, item, operation, explain) {
  if (operation === "glossary") return glossaryFields(host, item, explain);
  if (operation === "workflow") return workflowFields(host, item, explain);
  if (explain) {
    const fields = keys[operation].map(key => el("input", {type:"checkbox", value:key}));
    const overrides = el("fieldset", {className:"pref-steps"},
      node("legend", "", uiText("Уже задано в этом запросе")),
      ...fields.map(field => el("label", {}, field, aspects[field.value])));
    host.append(overrides);
    return () => ({override:fields.filter(field => field.checked).map(field => field.value)});
  }
  const labels = Object.fromEntries(keys[operation].map(key => [key, aspects[key]]));
  const aspect = selectField("key", labels, item.key);
  const choice = el("select", {name:"value", required:true});
  function updateChoices() {
    choice.replaceChildren(...variants[aspect.value].map(value => option(value, values[value])));
    if (item.key === aspect.value) choice.value = item.value;
  }
  aspect.addEventListener("input", updateChoices);
  updateChoices();
  if (keys[operation].length > 1) host.append(labelled(uiText("Что изменить"), aspect));
  host.append(labelled(keys[operation].length > 1 ? uiText("Ваш выбор") : aspects[aspect.value], choice));
  return () => ({key:aspect.value, value:choice.value});
}

export function buildFields(form, data, action, item = {}) {
  const explain = action === "resolve";
  const allowed = action === "signal" ? {ask:operations.ask, arrivals:operations.arrivals, retrospective:operations.retrospective} : operations;
  const operation = selectField("operation", allowed, item.operation);
  const scope = scopePicker(data, item);
  scope.required = true;
  const choices = node("div", "pref-grid");
  const hint = node("p", "muted", uiText("Выберите направление или проект. В разных областях можно использовать одно имя."));
  if (!data.directions.length) hint.replaceChildren(link(uiText("Создать направление"), "#new/direction", "text-link"));
  form.append(labelled(uiText("Задача"), operation), labelled(uiText("Область"), scope), hint, choices);
  let readChoice;
  function refreshFields() {
    const local = ["glossary", "workflow"].includes(operation.value);
    hint.hidden = !local;
    scope.options[0].disabled = local;
    if (local && scope.value === "vault") scope.selectedIndex = -1;
    choices.replaceChildren();
    readChoice = choiceFields(choices, operation.value === item.operation ? item : {}, operation.value, explain);
  }
  refreshFields();
  operation.addEventListener("input", refreshFields);
  const extra = action === "signal" ? correctionTask(data, form)
    : explain ? () => ({}) : endField(item, form);
  return () => {
    const fields = scopeFields(scope.value);
    if (!fields || !form.checkValidity()) return null;
    const body = {...fields, operation:operation.value, ...readChoice(), ...extra()};
    if (explain) return resolveFields(body, body.override);
    if (body.operation === "glossary" || body.operation === "workflow") body.key = keys[body.operation][0];
    return {action, ...body, ...(item.id ? {id:item.id} : {})};
  };
}
