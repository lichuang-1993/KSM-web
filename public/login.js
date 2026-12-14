const form = document.getElementById("web-login");
const fields = form.querySelector("fieldset");
const feedback = document.getElementById("login-error");

function showError(message) {
  feedback.textContent = message;
  feedback.hidden = false;
}

if (location.protocol === "https:") {
  fields.disabled = false;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    fields.disabled = true;
    feedback.hidden = true;
    try {
      const response = await fetch(form.action, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(values),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || result.ok !== true) throw new Error(result.error || "暂时无法登录工作台。");
      form.reset();
      location.reload();
    } catch (error) {
      showError(error.message);
      fields.disabled = false;
    }
  });
} else {
  showError("请通过 HTTPS 入口登录工作台。");
}
