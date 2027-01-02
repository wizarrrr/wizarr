/* The form on /cloud: sends the answer without a page load. Without
   JavaScript, the browser sends the form and src/index.js answers with a page. */
(function () {
  var form = document.getElementById('question');
  var error = document.getElementById('form-error');
  var button = form.querySelector('button');
  var label = button.textContent;
  var fields = form.elements;
  var sending = false;

  /* The email is needed only when its field is visible. */
  function update() { fields.email.required = fields.answer.value === 'yes' || fields.answer.value === 'maybe'; }
  form.addEventListener('change', update);
  addEventListener('pageshow', update);

  function thank(text) {
    var done = document.createElement('div');
    done.id = form.id; /* the links to the form go here now */
    done.className = 'ask done';
    done.innerHTML = '<h2 tabindex="-1"></h2>';
    done.firstChild.textContent = text;
    form.replaceWith(done);
    done.firstChild.focus();
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (sending) return;
    sending = true;
    error.textContent = '';
    button.textContent = 'Sending…';
    fetch(form.action, {
      method: 'POST',
      headers: { Accept: 'application/json' },
      body: new URLSearchParams(new FormData(form)),
      signal: AbortSignal.timeout(20000)
    }).then(function (response) {
      return response.json().then(function (result) {
        if (response.ok) return thank(result.text);
        error.textContent = result.text;
        if (result.field) fields[result.field].focus();
      });
    }).catch(function () {
      error.textContent = 'Your answer isn’t saved. Please try again later.';
    }).then(function () {
      sending = false;
      button.textContent = label;
    });
  });
})();
