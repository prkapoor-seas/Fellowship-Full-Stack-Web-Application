(() => {
  const assistant = document.getElementById('reply-assistant');
  if (!assistant) return;
  const compose = document.getElementById('message-body');
  const instruction = document.getElementById('reply-request');
  const suggestion = document.getElementById('reply-suggestion');
  const preview = document.getElementById('reply-preview');
  const feedback = document.getElementById('reply-feedback');
  const generate = document.getElementById('generate-reply');
  const use = document.getElementById('use-reply');

  document.querySelectorAll('a[href="#schedule-interview"], a[href="#guided-scheduling"]').forEach(link => {
    link.addEventListener('click', () => {
      const panel = document.querySelector(link.getAttribute('href'));
      if (panel?.tagName === 'DETAILS') panel.open = true;
    });
  });

  function openScheduling(result) {
    const panel = document.getElementById(result.scheduling_target);
    if (!panel) {
      feedback.textContent = 'Interview status changed. Refresh the thread to see current options.';
      return;
    }
    if (panel.tagName === 'DETAILS') panel.open = true;
    const length = result.duration_minutes;
    const input = panel.querySelector('input[name="assistant_duration"]');
    const note = panel.querySelector('.requested-duration');
    const display = panel.querySelector('[data-interview-duration]');
    note.textContent = '';
    if (input) input.value = '';
    if (length && input && [15, 30, 45, 60].includes(Number(length))) {
      input.value = String(length);
      if (display) display.textContent = String(length);
      note.textContent = `Using your requested ${length}-minute interview length.`;
    } else if (length) {
      note.textContent = `Requested interview length: ${length} minutes. Use 15, 30, 45, or 60 minutes.`;
    }
    (panel.querySelector('summary') || panel).focus();
    panel.scrollIntoView({block: 'start'});
  }

  async function generateReply() {
    if (generate.disabled) return;
    if (!instruction.value.trim()) {
      feedback.textContent = 'Enter a request for the assistant.';
      instruction.focus();
      return;
    }
    const data = new FormData();
    data.set('csrf_token', assistant.closest('form').elements.csrf_token.value);
    data.set('instruction', instruction.value.trim());
    data.set('draft', preview.hidden ? compose.value : suggestion.value);
    generate.disabled = use.disabled = true;
    instruction.readOnly = suggestion.readOnly = true;
    feedback.textContent = 'Drafting…';
    try {
      const response = await fetch(assistant.dataset.url, {method: 'POST', body: data});
      if (response.redirected) throw new Error('Please sign in again to draft a reply.');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Drafting is unavailable.');
      suggestion.value = result.draft;
      preview.hidden = false;
      instruction.value = '';
      instruction.placeholder = 'e.g. Make it shorter';
      generate.textContent = 'Revise draft';
      feedback.textContent = 'Review or edit your draft before using it.';
      if (result.open_scheduler) openScheduling(result);
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      generate.disabled = use.disabled = false;
      instruction.readOnly = suggestion.readOnly = false;
    }
  }
  generate.addEventListener('click', generateReply);
  instruction.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      generateReply();
    }
  });
  use.addEventListener('click', () => {
    compose.value = suggestion.value;
    preview.hidden = true;
    assistant.open = false;
    generate.textContent = 'Draft reply';
    instruction.placeholder = 'e.g. Make this reply shorter';
    feedback.textContent = '';
    compose.focus();
  });
})();
