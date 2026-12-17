import assert from "node:assert/strict";
import test from "node:test";
import {aggregateReadiness, checks, checkOutcome, checkSummary, childrenReadiness, contributionPoints, effectiveWeightLabels, fractionPercent, weightDescription, reading, readiness, threshold} from "../second_brain/web/gantt/gantt-okr-values.js";

test("an estimated result can have exact work inputs, a delivered result can have unknown inputs", () => {
  const estimate = {value:"65", hasEstimates:true, childHasEstimates:false, readinessBasis:"workEstimate"};
  assert.deepEqual(childrenReadiness(estimate), {value:"65", hasEstimates:false});
  const accepted = {value:"100", childValue:null, childHasEstimates:false, readinessBasis:"delivery"};
  assert.deepEqual(childrenReadiness(accepted), {value:null, hasEstimates:false});
});

test("independent views of outcome, criterion fulfilment and weighted work completion", () => {
  const kr = {unit:"мин", target:"15", measurement:{value:"0"}, progress:{value:"80"}, criteria:[
    {primary:true, unit:"мин", operator:"<=", target:"15", measurement:{value:"0"}, met:true},
    {kind:"boolean", met:null}
  ]};
  assert.equal(reading(kr),"0 мин");
  assert.equal(threshold(kr),"≤ 15 мин");
  assert.equal(checks(kr),"1 из 2");
  assert.equal(readiness(kr.progress),"80%");
  assert.equal(readiness({value:"70.6"}),"70,6%");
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

test("baseline and initiative completion do not count toward criterion checks", () => {
  const result = {criteria:[{baseline:{value:"17"},measurement:null,met:null}],progress:{value:"100"}};
  assert.equal(checkSummary(result),"С проверкой · 0 из 1");
  assert.equal(checkOutcome(result),"");
});

test("both a failed check and a zero reading count toward observation coverage", () => {
  const result = {criteria:[
    {measurement:{value:false},met:false},
    {measurement:{value:"0"},met:true},
    {measurement:null,met:null}
  ]};
  assert.equal(checkSummary(result),"С проверкой · 2 из 3");
  assert.equal(checkOutcome(result),"Выполнено 1 из 3");
  assert.equal(checkOutcome({criteria:[result.criteria[0]]}),"Выполнено 0 из 1");
});

test("checks awaiting verification remain distinct from failed and missing checks", () => {
  const unavailable = {measurement:{value:"17",source:{unavailable:true}},met:null};
  const beforeBaseline = {baseline:{date:"2026-11-02"},measurement:{date:"2026-11-01",value:"0"},met:null};
  const confirmed = {measurement:{value:true},met:true};
  assert.equal(checkOutcome({criteria:[unavailable]}),"Нужна сверка · 1");
  const inaccessible = {met:true, resolution:{status:"accepted_by_stakeholder", date:"2025-01-03",
    source:{path:"Notes/P.md", unavailable:true}}};
  assert.equal(checkOutcome({criteria:[inaccessible]}), "Нужна сверка · 1");
  const result = {criteria:[confirmed,unavailable,beforeBaseline,{measurement:null,met:null}]};
  assert.equal(checkSummary(result),"С проверкой · 3 из 4");
  assert.equal(checkOutcome(result),"Выполнено 1 из 4 · Нужна сверка · 2");
});

test("a legacy metric or frozen row without criterion data has no coverage or verdict", () => {
  for (const result of [{}, {criteria:[]}, {unit:"шт",measurement:{value:"0"}}]) {
    assert.equal(checkSummary(result),"");
    assert.equal(checkOutcome(result),"");
  }
  assert.equal(reading({unit:"шт",measurement:{value:"0"}}),"0 шт");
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
