<script lang="ts">
	let { saving }: { saving: boolean } = $props();
</script>

<!-- Always in the page, so that a screen reader announces it. The status role is for results. -->
<span class="ui-form__saving" aria-live="polite">{saving ? 'Saving…' : ''}</span>
