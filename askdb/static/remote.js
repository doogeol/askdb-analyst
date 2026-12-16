// Another PC opening askdb (/remote#<key>): the key is read from the `#` part, which is never sent in a
// request line, a log or a Referer, posted once, and dropped from the address bar; the answer sets the
// session cookie and the app opens.
const status = document.getElementById("remote-status");
const form = document.getElementById("remote-form");
const field = document.getElementById("remote-key");

async function enter(key) {
  status.textContent = "접속 키를 확인하는 중입니다…";
  try {
    const response = await fetch("/remote/enter", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }), credentials: "same-origin" });
    if (response.ok) { location.replace("/"); return; }
    const data = await response.json().catch(() => ({}));
    status.textContent = data.error || "접속하지 못했습니다.";
  } catch (error) {
    status.textContent = "askdb에 닿지 않습니다. 그 PC에서 askdb가 켜져 있는지 확인하세요.";
  }
  form.hidden = false;
  field.focus();
}

const given = decodeURIComponent(location.hash.slice(1));
if (location.hash) history.replaceState(null, "", location.pathname);
form.addEventListener("submit", (event) => { event.preventDefault(); enter(field.value.trim()); });
if (given) enter(given);
else { status.textContent = "접속 키를 적으세요."; form.hidden = false; field.focus(); }
