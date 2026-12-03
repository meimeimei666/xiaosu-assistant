const verifyButton = document.getElementById("verify-model");
const feedback = document.getElementById("model-result");
const form = verifyButton.form;

form.addEventListener("submit", async (event) => {
  if (event.submitter !== verifyButton) return;
  event.preventDefault();
  const data = new FormData(form);
  const controls = [...form.querySelectorAll("button, input")];
  controls.forEach((control) => { control.disabled = true; });
  feedback.hidden = false;
  feedback.className = "notice";
  feedback.textContent = "正在验证工具调用和流式输出…";
  try {
    const response = await fetch(verifyButton.formAction, { method: "POST", body: data });
    const html = new DOMParser().parseFromString(await response.text(), "text/html");
    const result = html.getElementById("model-result");
    if (!response.ok || !result?.textContent.trim()) throw new Error();
    feedback.className = result.className;
    feedback.textContent = result.textContent;
  } catch {
    feedback.className = "notice warning";
    feedback.textContent = "未能完成验证，请检查网络连接或重新登录后台。";
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
});
form.addEventListener("input", () => { feedback.hidden = true; });
