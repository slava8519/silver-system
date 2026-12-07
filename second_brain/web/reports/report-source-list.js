import {uiText} from "../shared/i18n.js";
import {sourcePicker} from "../gantt/gantt-okr-source.js";

const secondary = "button button-secondary";

export function sourceList(ui, form, initial, changed, pending) {
  const {node, button, labelled, notice} = ui;
  const sources = [...initial];
  const section = node("section", "report-source-editor");
  const header = node("div", "report-source-head"), rows = node("ul"), holder = node("div");
  let readPending;
  const add = button(uiText("Добавить источник"), secondary, () => { open(false); changed(); });
  header.append(node("h3", "report-subhead", uiText("Источники")), add);
  section.append(header, rows, holder); form.append(section);
  function draw() {
    rows.replaceChildren();
    for (const [index, source] of sources.entries()) {
      const item = node("li");
      const copy = node("div");
      if (source.claim) copy.append(node("strong", "", source.claim));
      copy.append(node("p", "", source.path + uiText(" · строка ") + source.line));
      if (source.quote) copy.append(node("blockquote", "", source.quote));
      const remove = button(uiText("Убрать"), "intake-action", () => { sources.splice(index, 1); draw(); changed(); add.focus(); });
      remove.setAttribute("aria-label", uiText("Убрать источник ") + source.path + uiText(", строка ") + source.line);
      item.append(copy, remove); rows.append(item);
    }
    rows.hidden = !sources.length;
  }
  function close() { readPending = null; add.hidden = false; holder.replaceChildren(); changed(); add.focus(); }
  function open(manual, saved, focus = true) {
    add.hidden = true; holder.replaceChildren();
    const fields = node("div", "report-source-fields");
    const feedback = node("div");
    holder.append(fields);
    const claim = node("input");
    claim.value = saved?.claim || "";
    let selected;
    if (manual) {
      const path = node("input"), line = node("input"), quote = node("input");
      line.type = "number"; line.min = 1;
      path.value = saved?.path || ""; line.value = saved?.line || ""; quote.value = saved?.quote || "";
      readPending = () => ({manual, path: path.value, line: line.value, quote: quote.value, claim: claim.value});
      fields.append(labelled(uiText("Путь к файлу от корня хранилища"), path), labelled(uiText("Номер строки"), line), labelled(uiText("Точная цитата (по желанию)"), quote));
      selected = () => {
        if (!path.value.trim() || !(Number(line.value) >= 1)) throw new Error(uiText("Укажите путь к файлу и номер строки."));
        return {path: path.value.trim(), line: Number(line.value), ...(quote.value ? {quote: quote.value} : {})};
      };
    } else {
      selected = sourcePicker(ui, fields, saved?.picker);
      readPending = () => ({manual, picker: selected.draft(), claim: claim.value});
    }
    fields.append(labelled(uiText("Какой тезис подтверждает источник (по желанию)"), claim));
    const tools = node("div", "work-tools");
    tools.append(button(uiText("Приложить источник"), secondary, () => {
      try {
        const src = selected();
        if (claim.value.trim()) src.claim = claim.value.trim();
        sources.push(src); draw(); close();
      } catch (error) { feedback.replaceChildren(notice(error.message)); }
    }), button(uiText("Отмена"), "intake-action", close));
    holder.append(button(manual ? uiText("Выбрать строку в заметке или проекте") : uiText("Указать путь и строку вручную"), "intake-action", () => {
      open(!manual, {claim: claim.value}); changed();
    }), feedback, tools);
    if (focus) fields.querySelector("input")?.focus();
  }
  draw();
  if (pending) open(pending.manual, pending, false);
  const getSources = (validate = true) => {
    if (validate && holder.childElementCount) throw new Error(uiText("Приложите выбранный источник или закройте его форму."));
    return sources;
  };
  getSources.pending = () => readPending?.();
  return getSources;
}
