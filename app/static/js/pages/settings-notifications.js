/**
 * Page module of Settings > Alerts (settings/notifications.html).
 * admin.html loads it one time; the dialogs come later with htmx.
 *
 * notificationAgentForm: the form of a notification agent
 * (modals/_notification_agent_form.html). It keeps the chosen service, so
 * that the template shows and requires only the fields of that service.
 * The first service comes from data-service.
 */
function register() {
    window.Alpine.data('notificationAgentForm', function () {
        return {
            service: '',
            init() {
                this.service = this.$el.dataset.service || '';
            },
        };
    });
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);
