<script lang="ts">
	interface Props {
		label: string;
		/** As in the books: "2026-12-24". */
		value: string;
		max?: string;
		error?: string;
		class?: string;
		/**
		 * Gets each day that's chosen. With the keyboard, the browser changes the field with every
		 * digit, so a day counts as chosen only on Enter or on leaving. Escape goes back.
		 */
		onchoose: (day: string) => void;
	}

	let { label, value, max, error, class: className, onchoose }: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-field ${className}` : 'ui-field');

	/** What the keyboard has got to, which isn't chosen yet. */
	let typed = $state<string | null>(null);
	let isTyping = false;

	function change(day: string) {
		if (isTyping) {
			typed = day;
		} else if (day && day !== value) {
			typed = null;
			onchoose(day);
		}
	}

	function confirm() {
		isTyping = false;
		const day = typed;
		typed = null;
		if (day && day !== value) {
			onchoose(day);
		}
	}

	function press(event: KeyboardEvent) {
		if (event.key === 'Enter') {
			event.preventDefault();
			confirm();
		} else if (event.key === 'Escape') {
			isTyping = false;
			typed = null;
		} else {
			isTyping = true;
		}
	}
</script>

<div class={classes} data-ui="field" data-invalid={error ? 'true' : undefined}>
	<label class="ui-field__label" data-ui="field-label" for="{id}-control">{label}</label>
	<input
		id="{id}-control"
		type="date"
		class="ui-field__control"
		data-ui="field-control"
		{max}
		aria-invalid={error ? 'true' : undefined}
		aria-describedby={error ? `${id}-error` : undefined}
		bind:value={() => typed ?? value, change}
		onkeydown={press}
		onpointerdown={() => (isTyping = false)}
		onblur={confirm}
	/>
	{#if error}
		<p id="{id}-error" class="ui-field__error" data-ui="field-error">{error}</p>
	{/if}
</div>
