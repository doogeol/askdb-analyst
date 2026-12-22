// South Korea, civil dates. No remote lookup or device timezone dependency.
// Lunar 1/1, 4/8 and 8/15 (non-leap), converted once with Korean Lunar Calendar.
// Calendar references and substitute-day rules:
// https://www.kasa.go.kr/prog/plcyBrf/brief/kor/sub01_01_04/view.do?mno=sub01_01_04&plcyBrfNo=431
// https://www.law.go.kr/lsLinkCommonInfo.do?chrClsCd=010202&lsJoLnkSeq=1027161473
const lunar = {
  2000: ["02-05", "05-11", "09-12"],
  2001: ["01-24", "05-01", "10-01"],
  2002: ["02-12", "05-19", "09-21"],
  2003: ["02-01", "05-08", "09-11"],
  2004: ["01-22", "05-26", "09-28"],
  2005: ["02-09", "05-15", "09-18"],
  2006: ["01-29", "05-05", "10-06"],
  2007: ["02-18", "05-24", "09-25"],
  2008: ["02-07", "05-12", "09-14"],
  2009: ["01-26", "05-02", "10-03"],
  2010: ["02-14", "05-21", "09-22"],
  2011: ["02-03", "05-10", "09-12"],
  2012: ["01-23", "05-28", "09-30"],
  2013: ["02-10", "05-17", "09-19"],
  2014: ["01-31", "05-06", "09-08"],
  2015: ["02-19", "05-25", "09-27"],
  2016: ["02-08", "05-14", "09-15"],
  2017: ["01-28", "05-03", "10-04"],
  2018: ["02-16", "05-22", "09-24"],
  2019: ["02-05", "05-12", "09-13"],
  2020: ["01-25", "04-30", "10-01"],
  2021: ["02-12", "05-19", "09-21"],
  2022: ["02-01", "05-08", "09-10"],
  2023: ["01-22", "05-27", "09-29"],
  2024: ["02-10", "05-15", "09-17"],
  2025: ["01-29", "05-05", "10-06"],
  2026: ["02-17", "05-24", "09-25"],
  2027: ["02-07", "05-13", "09-15"],
  2028: ["01-27", "05-02", "10-03"],
  2029: ["02-13", "05-20", "09-22"],
  2030: ["02-03", "05-09", "09-12"],
  2031: ["01-23", "05-28", "10-01"],
  2032: ["02-11", "05-16", "09-19"],
  2033: ["01-31", "05-06", "09-08"],
  2034: ["02-19", "05-25", "09-27"],
  2035: ["02-08", "05-15", "09-16"],
  2036: ["01-28", "05-03", "10-04"],
  2037: ["02-15", "05-22", "09-24"],
  2038: ["02-04", "05-11", "09-13"],
  2039: ["01-24", "04-30", "10-02"],
  2040: ["02-12", "05-18", "09-21"],
  2041: ["02-01", "05-07", "09-10"],
  2042: ["01-22", "05-26", "09-28"],
  2043: ["02-10", "05-16", "09-17"],
  2044: ["01-30", "05-05", "10-05"],
  2045: ["02-17", "05-24", "09-25"],
  2046: ["02-06", "05-13", "09-15"],
  2047: ["01-26", "05-02", "10-04"],
  2048: ["02-14", "05-20", "09-22"],
  2049: ["02-02", "05-09", "09-11"],
  2050: ["01-23", "05-28", "09-30"],
};

const special = {
  대통령선거: ["2002-12-19", "2007-12-19", "2012-12-19", "2017-05-09", "2022-03-09", "2025-06-03"],
  국회의원선거: ["2000-04-13", "2004-04-15", "2008-04-09", "2012-04-11", "2016-04-13", "2020-04-15", "2024-04-10"],
  전국동시지방선거: ["2002-06-13", "2006-05-31", "2010-06-02", "2014-06-04", "2018-06-13", "2022-06-01", "2026-06-03"],
  임시공휴일: ["2002-07-01", "2015-08-14", "2016-05-06", "2017-10-02", "2020-08-17", "2023-10-02", "2024-10-01", "2025-01-27"],
};
const years = new Map();
const weekday = day => new Date(day + "T00:00:00Z").getUTCDay();
function shift(day, delta) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + delta);
  return date.toISOString().slice(0, 10);
}

function calendar(year) {
  const days = new Map(), observed = new Set();
  const add = (day, name, weekend = false, festival = false) => {
    const before = days.get(day);
    days.set(day, before ? before + " · " + name : name);
    const dow = weekday(day);
    if ((weekend && (dow === 0 || dow === 6)) || (festival && dow === 0) ||
        ((weekend || festival) && before && dow !== 0 && dow !== 6)) observed.add(day);
  };
  const fixed = (date, name, since) => add(year + "-" + date, name, year >= since);
  fixed("01-01", "신정");
  fixed("03-01", "삼일절", 2022);
  if (year <= 2005) fixed("04-05", "식목일");
  if (year >= 2026) fixed("05-01", "노동절", 2026);
  fixed("05-05", "어린이날", 2014);
  fixed("06-06", "현충일");
  if (year <= 2007 || year >= 2026) fixed("07-17", "제헌절", 2026);
  fixed("08-15", "광복절", 2021);
  fixed("10-03", "개천절", 2021);
  if (year >= 2013) fixed("10-09", "한글날", 2021);
  fixed("12-25", "성탄절", 2023);
  const [newYear, buddha, harvest] = lunar[year];
  fixed(buddha, "부처님오신날", 2023);
  for (const [day, name] of [[newYear, "설날"], [harvest, "추석"]]) {
    for (const n of [-1, 0, 1]) add(shift(year + "-" + day, n), n ? name + " 연휴" : name, false, year >= 2014);
  }
  for (const [label, dates] of Object.entries(special)) {
    for (const day of dates) if (day.startsWith(year + "-")) add(day, label);
  }
  for (const original of [...observed].sort()) {
    let day = shift(original, 1);
    while (days.has(day) || [0, 6].includes(weekday(day))) day = shift(day, 1);
    days.set(day, "대체공휴일(" + days.get(original).replace(" 연휴", "") + ")");
  }
  return days;
}

export function holidayName(iso) {
  const year = String(iso).slice(0, 4);
  if (!Object.hasOwn(lunar, year)) return "";
  if (!years.has(year)) years.set(year, calendar(Number(year)));
  return years.get(year).get(iso) || "";
}

// Weekends apply to every calendar year. Only named holidays belong in a month's list.
export function dayOff(iso) {
  const holiday = holidayName(iso);
  return { holiday, label: holiday || ([0, 6].includes(weekday(iso)) ? "주말 휴일" : "") };
}
