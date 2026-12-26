<script lang="ts">
	interface Props {
		saving: boolean;
		/** How it looks where it isn't next to a form's buttons. */
		class?: string;
	}

	let { saving, class: className = 'ui-form__saving' }: Props = $props();
</script>

<!-- Always in the page, so that a screen reader announces it. The status role is for results. -->
<span class={saving ? className : undefined} aria-live="polite">{saving ? 'Saving…' : ''}</span>
