import assert from "node:assert/strict";
import test from "node:test";
import {aggregateReadiness, checks, checkSummary, contributionPoints, effectiveWeightLabels, fractionPercent, weightDescription, reading, readiness, threshold} from "../second_brain/web/gantt-okr-values.js";

test("independent views of outcome, criterion fulfilment and weighted work completion", () => {
  const kr = {unit:"мин", target:"15", measurement:{value:"0"}, progress:{value:"80"}, criteria:[
    {primary:true, unit:"мин", operator:"<=", target:"15", measurement:{value:"0"}, met:true},
    {kind:"boolean", met:null}
  ]};
  assert.equal(reading(kr),"0 мин");
  assert.equal(threshold(kr),"≤ 15 мин");
  assert.equal(checks(kr),"1 из 2");
  assert.equal(readiness(kr.progress),"80%");
  assert.equal(readiness({value:"70.6"}),"71%");
  assert.equal(readiness({value:null}),"—");
});

test("initiative contribution displays the exact reported points, including zero, independently of the total", () => {
  const progress = {
    value: null,
    contributions: {precise:"0.123456789012345678", zeroWeight:"0", unknownWeight:null, unknownReadiness:null}
  };
  assert.equal(contributionPoints(progress, "precise"), "0,123456789012345678 п. п.");
  assert.equal(contributionPoints(progress, "zeroWeight"), "0 п. п.");
  for (const id of ["unknownWeight", "unknownReadiness", "missingTask"]) {
    assert.equal(contributionPoints(progress, id), "—");
  }
  assert.equal(contributionPoints({}, "oldSnapshot"), "—");
});

test("legacy target preserves its unknown comparison and a cleared threshold stays empty", () => {
  assert.equal(threshold({unit:"кг",target:"4.2"}),"4,2 кг");
  assert.equal(threshold({criteria:[{primary:true,unit:"кг",operator:"<=",target:null}]}),"—");
  assert.equal(fractionPercent(null),"—");
  assert.match(fractionPercent("0"),/^0\s*%$/);
});

test("baseline alone never counts as a check", () => {
  const criteria = [{baseline:{value:"17"},measurement:null,met:null}];
  assert.equal(checkSummary({criteria}),"Нет проверок");
  criteria.push({measurement:{value:true},met:true});
  assert.equal(checkSummary({criteria}),"Выполнено 1 из 2");
  assert.equal(checkSummary({criteria:[{measurement:{value:"17"},met:null}]}),"Проверки без подтверждения");
});

test("quarter and goal readiness show up to two decimal places independently of the Gantt cell", () => {
  assert.equal(aggregateReadiness({value:"37.2768431"}), "37,28%");
  assert.equal(aggregateReadiness({value:"18.06"}), "18,06%");
  assert.equal(aggregateReadiness({value:"25.0000"}), "25%");
  assert.equal(aggregateReadiness({value:"0"}), "0%");
  assert.equal(aggregateReadiness({value:null}), "—");
});

test("complete effective shares add up to 100% even for repeating thirds in shuffled rows", () => {
  const third = "0.333333333333333333";
  const progress = {effectiveWeights:{c:third, excluded:"0", a:third, b:third}, value:null};
  const labels = effectiveWeightLabels(progress);
  assert.equal(labels.get("a"), fractionPercent("0.3334"));
  assert.equal(labels.get("b"), fractionPercent("0.3333"));
  assert.equal(labels.get("c"), fractionPercent("0.3333"));
  assert.deepEqual(weightDescription(labels, progress, "excluded", "0.25"),
    {text:fractionPercent(0), baseNote:"Исходный вес · " + fractionPercent("0.25"), precisionNote:""});
  assert.equal(weightDescription(labels, progress, "a", third).baseNote, "");
});

test("missing or partial weights keep their actual coverage and original editable values", () => {
  const progress = {effectiveWeights:{some:"0.2", unknown:null, excluded:"0"}};
  const labels = effectiveWeightLabels(progress);
  assert.equal(labels.get("some"), fractionPercent("0.2"));
  assert.deepEqual(weightDescription(labels, progress, "unknown", "0.15"),
    {text:"—", baseNote:"Исходный вес · " + fractionPercent("0.15"), precisionNote:""});
  assert.equal(weightDescription(labels, progress, "unknown", null).baseNote, "");
  assert.equal(effectiveWeightLabels({effectiveWeights:{a:"0.55", b:"0.2"}}).get("a"), fractionPercent("0.55"));
  assert.equal(effectiveWeightLabels({}).size, 0);
});


test("a positive effective share rounded to zero keeps its actual value visible", () => {
  const progress = {effectiveWeights:{tiny:"0.00000012", rest:"0.99999988"}};
  const labels = effectiveWeightLabels(progress);
  assert.equal(labels.get("tiny"), fractionPercent(0));
  assert.match(weightDescription(labels, progress, "tiny", "0.00000012").precisionNote, /0,000012\s*%/);
  assert.equal(labels.get("rest"), fractionPercent(1));
});
