<script lang="ts" module>
	export interface SelectOption {
		value: string;
		label: string;
	}

	/** Options under a heading of their own. */
	export interface SelectGroup {
		label: string;
		options: SelectOption[];
	}
</script>

<script lang="ts">
	interface Props {
		label: string;
		/** Only for screen readers, where the place says what it is for. */
		labelHidden?: boolean;
		/** Shown in brackets after the label, such as "optional". */
		qualifier?: string;
		value: string;
		options: (SelectOption | SelectGroup)[];
		error?: string;
		hint?: string;
		disabled?: boolean;
		class?: string;
		/**
		 * Gets each choice instead of `value`. With the keyboard, the browser changes the field with
		 * every step, so one counts as chosen only on Enter or on leaving. Escape goes back.
		 */
		onchoose?: (value: string) => void;
	}

	let {
		label,
		labelHidden = false,
		qualifier,
		value = $bindable(),
		options,
		error,
		hint,
		disabled = false,
		class: className,
		onchoose
	}: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-field ${className}` : 'ui-field');

	/** Where the keyboard has got to, which isn't chosen yet. */
	let reached = $state<string | null>(null);
	/** When a key was pressed that may take a step, until it's let go. */
	let steppedAt = -Infinity;
	/** A step follows its key at once. A key that opens the list, as on a Mac, is long before. */
	const AT_ONCE = 500;

	function change(next: string) {
		if (!onchoose) {
			value = next;
		} else if (performance.now() - steppedAt < AT_ONCE) {
			reached = next === value ? null : next;
		} else {
			reached = null;
			onchoose(next);
		}
	}

	function confirm() {
		if (reached !== null) {
			const next = reached;
			reached = null;
			onchoose?.(next);
		}
	}

	function endStep() {
		steppedAt = -Infinity;
	}

	function press(event: KeyboardEvent) {
		if (event.key !== 'Enter' && event.key !== 'Escape') {
			steppedAt = performance.now();
			return;
		}
		endStep();
		if (reached !== null) {
			event.preventDefault();
			if (event.key === 'Enter') {
				confirm();
			} else {
				reached = null;
			}
		}
	}

	function leave(event: FocusEvent) {
		// Someone who looks at another window comes back to where they were.
		if (document.activeElement !== event.currentTarget || document.hasFocus()) {
			confirm();
		}
	}
</script>

<div class={classes} data-ui="field" data-invalid={error ? 'true' : undefined}>
	{#if !labelHidden}
		<label class="ui-field__label" data-ui="field-label" for="{id}-control">
			{label}{#if qualifier}<span class="ui-field__qualifier">{` (${qualifier})`}</span>{/if}
		</label>
	{/if}
	<select
		id="{id}-control"
		class="ui-field__control"
		data-ui="field-control"
		aria-label={labelHidden ? label : undefined}
		aria-invalid={error ? 'true' : undefined}
		aria-describedby={error ? `${id}-error` : hint ? `${id}-hint` : undefined}
		{disabled}
		bind:value={() => reached ?? value, change}
		onkeydown={press}
		onkeyup={endStep}
		onpointerdown={endStep}
		onblur={leave}
	>
		{#each options as option, index (index)}
			{#if 'options' in option}
				<optgroup label={option.label}>
					{#each option.options as { value, label } (value)}
						<option {value}>{label}</option>
					{/each}
				</optgroup>
			{:else}
				<option value={option.value}>{option.label}</option>
			{/if}
		{/each}
	</select>
	{#if error}
		<p id="{id}-error" class="ui-field__error" data-ui="field-error">{error}</p>
	{/if}
	{#if hint}
		<p id="{id}-hint" class="ui-field__hint" data-ui="field-hint">{hint}</p>
	{/if}
</div>
