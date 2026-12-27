/* Which bank a card number belongs to and how the number is written on a drawn card (DESIGN_SYSTEM.md §6-7): for the shop's own
   cards in the panel (bank-cards.js) and the card a customer pays to in the Mini App (miniapp/render.js). */
(function (root) {
  "use strict";

  var UNKNOWN_BANK = "کارت بانکی";
  // The first six digits say which bank gave the card.
  var BANKS = {
    "ملی": ["603799"], "سپه": ["589210", "627381", "636949", "639599", "505801", "639370"], "صنعت و معدن": ["627961"],
    "کشاورزی": ["603770", "639217"], "مسکن": ["628023"], "پست بانک": ["627760"], "توسعهٔ تعاون": ["502908"],
    "اقتصاد نوین": ["627412"], "پارسیان": ["622106", "627884", "639194"], "پاسارگاد": ["502229", "639347"],
    "کارآفرین": ["627488", "502910"], "سامان": ["621986"], "سینا": ["639346"], "سرمایه": ["639607"], "آینده": ["636214"],
    "شهر": ["502806", "504706"], "دی": ["502938"], "صادرات": ["603769"], "ملت": ["610433", "991975"],
    "تجارت": ["627353", "585983"], "رفاه": ["589463"], "ایران زمین": ["505785"], "گردشگری": ["505416"],
    "خاورمیانه": ["585947", "505809"], "مهر ایران": ["606373"], "رسالت": ["504172"], "ملل": ["606256"], "نور": ["507677"],
  };

  /** Only the digits of what was typed, Persian and Arabic ones as Latin. */
  function digitsOf(text) {
    return String(text || "").replace(/[۰-۹]/g, function (d) { return String(d.charCodeAt(0) - 0x06F0); })
      .replace(/[٠-٩]/g, function (d) { return String(d.charCodeAt(0) - 0x0660); }).replace(/\D/g, "");
  }

  function bankOf(number) {
    var start = digitsOf(number).slice(0, 6);
    var name = Object.keys(BANKS).find(function (bank) { return BANKS[bank].indexOf(start) !== -1; });
    if (!name) return UNKNOWN_BANK;
    return name.indexOf("بانک") === -1 ? "بانک " + name : name;
  }

  function inFours(number) { return digitsOf(number).replace(/(\d{4})(?=\d)/g, "$1 "); }

  root.PGBanks = Object.freeze({ digitsOf: digitsOf, bankOf: bankOf, inFours: inFours });
  if (typeof module === "object" && module.exports) module.exports = root.PGBanks;
})(typeof window === "object" ? window : globalThis);
