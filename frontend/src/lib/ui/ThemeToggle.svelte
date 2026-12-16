<script lang="ts">
	import { cycleThemeMode, getThemeLabel, getThemeMode } from '$lib/design/theme.svelte';

	interface Props {
		class?: string;
	}

	let { class: className }: Props = $props();

	const mode = $derived(getThemeMode());
	const label = $derived(getThemeLabel(mode));
	const classes = $derived(className ? `ui-theme-toggle ${className}` : 'ui-theme-toggle');
</script>

<button
	type="button"
	class={classes}
	data-ui="theme-toggle"
	data-theme-mode={mode}
	onclick={cycleThemeMode}
>
	Theme: {label}
</button>
