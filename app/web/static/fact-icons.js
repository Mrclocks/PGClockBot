/* The quiet line icon beside each label of a details list (DESIGN_SYSTEM.md §6): a name at one side, its value at the
   other. The label itself picks the icon, so every card of the panel and of the Mini App shows one drawing for one
   meaning. Same drawings as icon() in _icons.html. In the panel this file also puts the icons in, for cards written by
   the server, loaded later or built by a script; the Mini App asks for the markup (rows.js). */
(function (root) {
  'use strict';

  var PATHS = {
    user: 'M12 11.2a3.2 3.2 0 1 0 0-6.4 3.2 3.2 0 0 0 0 6.4zM5 19a7 7 0 0 1 14 0',
    number: 'M5 9h15M4 15h15M10 4 8 20M16 4l-2 16',
    at: 'M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM15.5 8.5v4.7a2.3 2.3 0 0 0 4.5 0V12a8 8 0 1 0-3.4 6.5',
    plan: 'M4 7h16M4 12h16M4 17h10',
    money: 'M5.5 6h13A2.5 2.5 0 0 1 21 8.5v7a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 15.5v-7A2.5 2.5 0 0 1 5.5 6zM12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
    wallet: 'M5.5 6h13A2.5 2.5 0 0 1 21 8.5v8a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5v-8A2.5 2.5 0 0 1 5.5 6zM16 12.5h5',
    card: 'M5.5 6h13A2.5 2.5 0 0 1 21 8.5v8a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5v-8A2.5 2.5 0 0 1 5.5 6zM3 10.5h18M7 15h3',
    time: 'M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM12 8v4l3 2',
    day: 'M7 3v3M17 3v3M4 9h16M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z',
    traffic: 'M4 19V5M4 19h16M7 15l4-4 3 3 5-6',
    state: 'M3 12h4l3-8 4 16 3-8h4',
    server: 'M5 4h14a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zM5 13h14a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2zM7 7.5h.01M7 16.5h.01',
    shield: 'M12 3 4.5 6.5v5.2c0 4.7 3.2 8 7.5 9.3 4.3-1.3 7.5-4.6 7.5-9.3V6.5L12 3zM9 12l2 2 4-4',
    star: 'm12 4 2.5 5 5.5.8-4 3.9.9 5.5L12 16.6l-4.9 2.6.9-5.5-4-3.9 5.5-.8z',
    text: 'M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H9l-4 4V6a1 1 0 0 1 1-1z',
    group: 'M13.5 8a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0zM3.5 20a6.5 6.5 0 0 1 13 0M15.6 4.8a3.5 3.5 0 0 1 0 6.4M18.2 14.3A6.5 6.5 0 0 1 20.5 20',
    tag: 'M3.5 12.2V5A1.5 1.5 0 0 1 5 3.5h7.2l8.3 8.3a1.5 1.5 0 0 1 0 2.1l-6.6 6.6a1.5 1.5 0 0 1-2.1 0zM8 8h.01',
    link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
    globe: 'M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM12 4v16M4 12h16',
    phone: 'M9.5 3h5A2.5 2.5 0 0 1 17 5.5v13a2.5 2.5 0 0 1-2.5 2.5h-5A2.5 2.5 0 0 1 7 18.5v-13A2.5 2.5 0 0 1 9.5 3zM11 18h2',
    gift: 'M4.5 8.5h15a1 1 0 0 1 1 1v2a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1v-2a1 1 0 0 1 1-1zM5 12.5V20h14v-7.5M12 8.5V20M12 8.5C10.5 5.5 7 5.5 7 7.3c0 1.4 3 1.2 5 1.2zM12 8.5c1.5-3 5-3 5-1.2 0 1.4-3 1.2-5 1.2z',
    percent: 'M19 5 5 19M9.7 7.5a2.2 2.2 0 1 1-4.4 0 2.2 2.2 0 0 1 4.4 0zM18.7 16.5a2.2 2.2 0 1 1-4.4 0 2.2 2.2 0 0 1 4.4 0z',
    alert: 'M12 9v4M12 16h.01M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z',
    refresh: 'M20 11a8 8 0 1 0-2.3 6M20 5v6h-6',
    receipt: 'M7 4h10a2 2 0 0 1 2 2v14l-3-2-2 2-2-2-2 2-2-2-3 2V6a2 2 0 0 1 2-2zM9 9h6M9 13h4',
    qr: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h2v2M20 14v6h-6',
    external: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
    guide: 'M12 6c-2-1.5-5-2-8-1v13c3-1 6-.5 8 1 2-1.5 5-2 8-1V5c-3-1-6-.5-8 1zM12 6v13',
    bell: 'M6 10a6 6 0 0 1 12 0c0 5 2 6.5 2 6.5H4S6 15 6 10zM10 20h4',
    pencil: 'M4 20h4L19.5 8.5a2.1 2.1 0 0 0-3-3L5 17zM14.5 7.5l3 3',
    move: 'M4 8h13l-3-3M20 16H7l3 3',
    pause: 'M9 5v14M15 5v14',
    info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01',
  };

  // The first rule a label meets wins, so the narrow words stand before the wide ones.
  var RULES = [
    [/^نامشخص/, 'info'],
    [/هشدار/, 'bell'], [/خودکار/, 'refresh'], [/نام‌گذاری|تغییر نام/, 'pencil'], [/اضطراری/, 'time'], [/انتقال/, 'move'], [/توقف/, 'pause'], [/^فرستاده شد/, 'state'], [/^استفاده$/, 'number'],
    [/صفحهٔ اصلی/, 'phone'], [/QR/, 'qr'], [/باز کردن/, 'external'], [/آموزش/, 'guide'],
    [/اعتماد|امنیت|سلامت/, 'shield'], [/خطا|علت|دلیل|رد ?شده|جعلی|^نرسید|رسید ردشده/, 'alert'],
    [/اطلاعات از|به‌روز|آپدیت|تلاش/, 'refresh'], [/لینک|آدرس|دامنه/, 'link'],
    [/کیف پول|موجودی|واریز از/, 'wallet'], [/تخفیف|سهم|ضریب|کاهش|کش‌بک|^درصد/, 'percent'],
    [/کارت|روش|پرداخت از طریق|درگاه|به نام/, 'card'],
    [/یوزرنیم|نام کاربری/, 'at'],
    [/شماره|آیدی|شناسه|پیگیری|پورت|^کد|sha256|اکانت|تعداد|ترتیب/, 'number'],
    [/مبلغ|قیمت|هزینه|بدهی|نرخ|پرداخت|مجموع خرید|سقف اعتبار|ارز|قابل|اعتبار فروشگاه|فروش|درآمد/, 'money'],
    [/عضو از|پایان|انقضا|سررسید|تاریخ|شروع|^از$|اعتبار|دوره/, 'day'],
    [/زمان|مدت|آخرین|اولین|بازدید|روز|رسیده|تأخیر|پاسخ|بازهٔ|انجام$|ثبت$/, 'time'],
    [/حجم|مصرف|ترافیک|آپلود|دانلود|مانده|افزایش/, 'traffic'],
    [/امتیاز|سطح|شانس|جایزه/, 'star'], [/هدیه|کوپن|دعوت/, 'gift'],
    [/گروه|کاربران|مخاطب|گیرنده|ادمین‌ها|نماینده‌ها|^برای هر نفر/, 'group'],
    [/مشتری|کاربر|نماینده|ادمین|مالک|توسط|نام|انجام‌دهنده|ثبت‌کننده|پرداخت‌کننده|فرستنده|تلگرام|منتسب/, 'user'],
    [/پلن|بسته|قالب|دسته/, 'plan'], [/سرویس|نود|هاست|اینباند|نسخه|فایل|بکاپ/, 'server'],
    [/سفارش|رسید|بابت|درخواست|خرید|صورت‌حساب/, 'receipt'], [/وضعیت|حالت|نتیجه|تحویل|مرحله/, 'state'],
    [/کانال|پروتکل|اتصال|ترابری|IP|وب|اپراتور/, 'globe'], [/دستگاه|برنامه|ربات/, 'phone'],
    [/پشتیبانی|توضیح|متن|پیام|یادداشت|شرح|موضوع|عنوان|جزئیات|سوال/, 'text'],
    [/برچسب|تگ|نوع|رنگ|اولویت|نقش/, 'tag'],
  ];

  function nameFor(label) {
    var text = String(label || '').replace(/\s+/g, ' ').trim();
    var rule = RULES.find(function (one) { return one[0].test(text); });
    return rule ? rule[1] : 'info';
  }

  function svgFor(label) {
    return '<svg class="fact-ico" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="' + PATHS[nameFor(label)] + '"/></svg>';
  }

  var api = { nameFor: nameFor, svgFor: svgFor, names: Object.keys(PATHS) };
  root.FactIcons = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (!root.document || !root.document.documentElement.hasAttribute('data-calendar')) return;

  // A row whose name is the thing itself (a service, a person) and a row that acts have no label to mark.
  var LABELS = '.card-row:not(.card-row--act) > .card-row-name:not(.is-subject), .deposit-lines .bc-line-copy, '
    + '.link-health-rows:not(.link-health-rows-3) dt';

  function mark(label) {
    if (label.querySelector('.fact-ico')) return;
    label.insertAdjacentHTML('afterbegin', svgFor(label.textContent));
    label.classList.add('has-fact-ico');
  }

  function markWithin(node) {
    if (node.nodeType !== 1) return;
    if (node.matches(LABELS)) mark(node);
    node.querySelectorAll(LABELS).forEach(mark);
  }

  markWithin(root.document.documentElement);
  new MutationObserver(function (records) {
    records.forEach(function (record) { record.addedNodes.forEach(markWithin); });
  }).observe(root.document.documentElement, { childList: true, subtree: true });
})(typeof window !== 'undefined' ? window : globalThis);
