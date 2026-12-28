"use strict";
const assert = require("node:assert/strict");
const { fill, rowsOf } = require("../app/web/static/bot-view.js");

assert.equal(fill("سلام {name}، به {shop_title} {other}", { name: "علی", shop_title: "کلاک" }), "سلام علی، به کلاک {other}");
assert.equal(fill("{toString}", {}), "{toString}", "only the page's own variables are filled");
assert.equal(fill(null, {}), "");

const keys = ["shop", "services", "wallet", "support", "loyalty"];
assert.deepEqual(rowsOf(keys, 2, null), [["shop", "services"], ["wallet", "support"], ["loyalty"]]);
assert.deepEqual(rowsOf(["shop", "wallet"], 1, null), [["shop"], ["wallet"]]);
// The same cases as menu_rows.arrange: the panel and the bot must agree.
const saved = [["shop"], ["services", "wallet", "support"], ["loyalty"]];
assert.deepEqual(rowsOf(keys, 2, saved), saved);
assert.deepEqual(rowsOf(["shop", "wallet", "support", "loyalty"], 2, saved), [["shop"], ["wallet", "support"], ["loyalty"]], "a hidden button shortens its row");
assert.deepEqual(rowsOf(["services", "shop", "wallet"], 2, saved), [["services", "shop"], ["wallet"]], "another order drops the saved rows");
assert.deepEqual(rowsOf(["shop", "trial", "services", "wallet"], 2, [["shop"], ["services", "wallet"]]), [["shop"], ["trial"], ["services", "wallet"]]);
console.log("bot_view tests passed");
