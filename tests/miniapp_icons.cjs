"use strict";
// Prints how the Mini App draws the icons and shortcut squares that tests/test_miniapp_icons.py asks for, as JSON.
const { loadMiniApp } = require("./miniapp_env.cjs");

const { rows, staff } = loadMiniApp({ routes: () => ({ status: 404, body: {} }) }).mini;
const { icons, shortcuts } = JSON.parse(process.argv[2]);
const draw = (names, html) => Object.fromEntries(names.map((name) => [name, html(name)]));
process.stdout.write(JSON.stringify({ icons: draw(icons, rows.icon), shortcuts: draw(shortcuts, (key) => rows.tileHtml(staff.shortcutTile(key))) }));
