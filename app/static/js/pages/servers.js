/**
 * Servers (settings/servers.html): serverForm shows the options of the
 * chosen server type in the add and edit form.
 */
function register() {
    window.Alpine.data('serverForm', () => ({
        type: '',
        init() {
            this.type = this.$root.querySelector('select[name="server_type"]').value;
        },
    }));
}

if (window.Alpine) register();
else document.addEventListener('alpine:init', register);
