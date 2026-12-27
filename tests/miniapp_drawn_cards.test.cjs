"use strict";
// The Mini App's drawn things: the card to pay to, the ticket of a discount code, the share card and the empty states.
const assert = require("node:assert/strict");
for (const file of ["miniapp/core.js", "fact-icons.js", "miniapp/rows.js", "wheel-face.js", "bank-names.js", "miniapp/render.js", "miniapp/staff-people.js", "miniapp/staff-money.js"]) {
  require(`../app/web/static/${file}`);
}
const { core, render: R, rows, money } = globalThis.PGMini;
const HOSTILE = '"><img src=x onerror=alert(1)>';

const pay = (over) => R.topupPayHtml({ method: "card", amount: 250000, payment_id: 1204, card_number: "6037991122334455", card_holder: "سارا", ...over });
let html = pay();
assert.match(html, /class="bank-card" data-action="copy-value" data-value="6037991122334455"/, "a touch copies the number without spaces");
assert.match(html, /بانک ملی[^]*6037 9911 2233 4455[^]*سارا/);
assert.equal(html.split("سارا").length - 1, 2, "the holder is on the card and in its name for a screen reader, not in a row again");
assert.match(html, /۲۵۰٬۰۰۰/);
assert.match(pay({ card_number: "۶۰۳۷-۹۹۱۱-۲۲۳۳-۴۴۵۵" }), /بانک ملی[^]*6037 9911 2233 4455/, "a number typed in Persian digits");
assert.match(pay({ card_number: "1111222233334444" }), /کارت بانکی/, "an unknown bank has a neutral name");
html = pay({ card_number: "IR060120000000000000000001" });
assert.match(html, /class="bank-card-number">IR060120000000000000000001</, "an account number keeps its letters");
assert.ok(!pay({ card_number: "" }).includes("bank-card"), "no card is drawn without a number");
html = pay({ card_number: HOSTILE, card_holder: HOSTILE });
assert.ok(!html.includes("<img"));

html = R.rewardCodeHtml("CLUB-A7", 20);
assert.match(html, /class="ticket" data-action="copy-value" data-value="CLUB-A7"/);
assert.match(html, /۲۰٪/);
assert.doesNotMatch(R.rewardCodeHtml("CLUB-A7"), /٪/, "an unknown share is not written as zero");
assert.ok(!R.rewardCodeHtml(HOSTILE, 5).includes("<img"));

const method = (key, label, amount, count, share_pct) => ({ method: key, label, amount, count, share_pct });
html = money.reportHtml({ period: "week", total: 1000, orders: 3, renewals: 0, previous_orders: 0, previous_renewals: 0, days: [],
  methods: [method("card", "کارت", 750, 2, 75), method("wallet", "کیف پول", 250, 1, 25), method("staff_free", HOSTILE, 0, 1, 0)] });
assert.match(html, /<i class="is-blue" style="--w:750"><\/i><i class="is-green" style="--w:250"><\/i><\/span>/, "a part of nothing has no piece");
assert.match(html, /aria-label="سهم هر بخش: کارت ۷۵٪، کیف پول ۲۵٪"/);
assert.match(html, /<bdi>۴<\/bdi>[^]*پرداخت/, "the payments are counted");
assert.ok(!html.includes("<img"));
assert.equal(rows.shareHtml("روش پرداخت", "", "", []), "", "no card without a part");

const drawing = (tile) => /<svg[^]*?<\/svg>/.exec(R.emptyHtml(tile, "x"))[0];
assert.equal(new Set(["svc", "coins", "chat", "book", ["check", "green"]].map(drawing)).size, 5, "each empty screen has its own drawing");

const words = { nodeType: 3, textContent: "کپی" };
const classes = () => ({ add() {}, remove() {} });
const capsule = { className: "", childNodes: [words], dataset: {}, classList: classes() };
globalThis.setTimeout = () => 0;
core.markCopied({ className: "bank-card", dataset: {}, childNodes: [], querySelector: () => capsule, classList: classes() });
assert.equal(words.textContent, "کپی شد", "the capsule on the card answers the touch");
console.log("miniapp drawn cards tests passed");
