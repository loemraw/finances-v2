<script lang="ts">
	import { SelectField, TextField } from '$lib/ui';
	import { choiceOf, NEW_ASSET, type HoldingDraft } from './holding-draft.svelte';
	import { MAX_LENGTH, SIGN_HINT } from './data';

	let { draft }: { draft: HoldingDraft } = $props();

	const options = $derived([
		...(draft.mustChoose ? [{ value: '', label: 'Choose…' }] : []),
		...draft.assets.map(({ symbol, name }) => ({
			value: choiceOf(symbol),
			label: name ? `${name} (${symbol})` : symbol
		})),
		{ value: NEW_ASSET, label: 'Something new…' }
	]);
</script>

<SelectField
	label="What's in it?"
	{options}
	error={draft.errors.choice}
	bind:value={draft.choice}
/>
{#if draft.isNew}
	<div class="ui-form__row">
		<TextField
			label="What is it?"
			class="ui-field--grow"
			maxlength={MAX_LENGTH.name}
			bind:value={draft.newName}
			error={draft.errors.newName}
		/>
		<TextField
			label="Ticker"
			qualifier="optional"
			class="ui-field--short"
			mono
			maxlength={MAX_LENGTH.symbol}
			bind:value={draft.newTicker}
		/>
	</div>
{/if}
<div class="ui-form__row">
	<TextField
		label={draft.isMain ? 'Balance' : 'How many?'}
		class="ui-field--grow"
		mono
		hint={draft.isPriced ? undefined : SIGN_HINT}
		bind:value={draft.amount}
		error={draft.errors.amount}
	/>
	{#if draft.isPriced}
		<TextField
			label="Price of one"
			qualifier="{draft.main}, optional"
			class="ui-field--grow"
			mono
			inputmode="decimal"
			hint={draft.chosen ? `Used in every account that holds ${draft.chosen.symbol}.` : undefined}
			bind:value={draft.price}
			error={draft.errors.price}
		/>
	{/if}
</div>
