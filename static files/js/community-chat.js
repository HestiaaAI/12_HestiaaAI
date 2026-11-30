(() => {
  const panel = document.querySelector("[data-chat-url]");
  const stream = document.getElementById("event-chat-stream");
  if (!panel || !stream) return;

  let lastId = Math.max(0, ...Array.from(stream.querySelectorAll("[data-message-id]"), node => Number(node.dataset.messageId)));

  function addMessage(item) {
    if (stream.querySelector(`[data-message-id="${item.id}"]`)) return;
    document.getElementById("event-chat-empty")?.remove();
    const bubble = document.createElement("div");
    bubble.className = `event-chat-message${item.mine ? " is-mine" : ""}`;
    bubble.dataset.messageId = item.id;
    const name = document.createElement("strong");
    const body = document.createElement("p");
    const time = document.createElement("time");
    name.textContent = item.author;
    body.textContent = item.message;
    time.textContent = item.time;
    bubble.append(name, body, time);
    stream.appendChild(bubble);
    lastId = Math.max(lastId, item.id);
    stream.scrollTop = stream.scrollHeight;
  }

  async function refresh() {
    if (document.hidden) return;
    try {
      const response = await fetch(`${panel.dataset.chatUrl}?after=${lastId}`, {headers: {"X-Requested-With": "XMLHttpRequest"}});
      if (!response.ok) return;
      const payload = await response.json();
      payload.messages.forEach(addMessage);
    } catch (_) {
      // The regular form still works if the live refresh is temporarily offline.
    }
  }

  const form = document.getElementById("event-chat-compose");
  form?.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: {"X-Requested-With": "XMLHttpRequest"},
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "Message could not be sent.");
      addMessage(payload.message);
      form.reset();
    } catch (error) {
      window.alert(error.message);
    } finally {
      button.disabled = false;
      form.querySelector("input[name='message']")?.focus();
    }
  });

  stream.scrollTop = stream.scrollHeight;
  window.setInterval(refresh, 3000);
})();
