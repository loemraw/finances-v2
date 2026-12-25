<script lang="ts">
	import { RadioGroup, SelectField, TextField } from '$lib/ui';
	import { NEW_ASSET, type HoldingDraft } from './holding-draft.svelte';
	import { MAX_LENGTH, shortName, SIDES } from './data';

	let { draft, hint }: { draft: HoldingDraft; hint?: string } = $props();

	const options = $derived([
		...(draft.mustChoose ? [{ value: '', label: 'Choose…' }] : []),
		...draft.assets.map((asset) => ({
			value: String(asset.id),
			label: asset.symbol ? `${asset.name} (${asset.symbol})` : asset.name
		})),
		{ value: NEW_ASSET, label: 'Something new…' }
	]);
	const chosen = $derived(draft.assets.find((asset) => String(asset.id) === draft.choice));
	const code = $derived(draft.currency.symbol);
</script>

<SelectField
	label="What's in it?"
	{options}
	{hint}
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
			maxlength={MAX_LENGTH.ticker}
			bind:value={draft.newTicker}
		/>
	</div>
{/if}
<div class="ui-form__row">
	<TextField
		label={draft.isCurrency ? 'Balance' : 'How many?'}
		class="ui-field--grow"
		mono
		inputmode="decimal"
		bind:value={draft.amount}
		error={draft.errors.amount}
	/>
	{#if !draft.isCurrency}
		<TextField
			label="Price of one"
			qualifier={code ? `${code}, optional` : 'optional'}
			class="ui-field--grow"
			mono
			inputmode="decimal"
			hint={chosen ? `Used in every account that holds ${shortName(chosen)}.` : undefined}
			bind:value={draft.price}
			error={draft.errors.price}
		/>
	{/if}
</div>
<RadioGroup label="Do you own it or owe it?" options={SIDES} bind:value={draft.side} />
