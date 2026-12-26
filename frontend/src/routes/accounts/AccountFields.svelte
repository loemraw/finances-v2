<script lang="ts">
	import { CheckboxField, SelectField, TextField } from '$lib/ui';
	import { NEW_BANK, NO_BANK, type AccountDraft } from './account-draft.svelte';
	import { KINDS, MAX_LENGTH } from './data';

	interface Props {
		draft: AccountDraft;
		/** A bank that lists the account tells it apart already. */
		asksLast4?: boolean;
	}

	let { draft, asksLast4 = true }: Props = $props();

	const options = $derived([
		{ value: NO_BANK, label: 'No bank' },
		...draft.banks.map((bank) => ({ value: bank, label: bank })),
		{ value: NEW_BANK, label: 'Another bank…' }
	]);
</script>

<TextField
	label="Name"
	maxlength={MAX_LENGTH.name}
	bind:value={draft.name}
	error={draft.errors.name}
/>
{#if !draft.account}
	<SelectField
		label="What is it?"
		options={[{ value: '', label: 'Choose…' }, ...KINDS]}
		bind:value={draft.kind}
		error={draft.errors.kind}
	/>
{/if}
<div class="ui-form__row">
	{#if draft.banks.length === 0}
		<TextField
			label="Bank"
			qualifier="optional"
			class="ui-field--grow"
			maxlength={MAX_LENGTH.name}
			bind:value={draft.newBank}
		/>
	{:else}
		<SelectField
			label="Bank"
			qualifier="optional"
			class="ui-field--grow"
			{options}
			bind:value={draft.bank}
		/>
		{#if draft.bank === NEW_BANK}
			<TextField
				label="Bank name"
				class="ui-field--grow"
				maxlength={MAX_LENGTH.name}
				bind:value={draft.newBank}
				error={draft.errors.bank}
			/>
		{/if}
	{/if}
	{#if asksLast4}
		<TextField
			label="Last 4 digits"
			qualifier="optional"
			class="ui-field--short"
			mono
			inputmode="numeric"
			maxlength={MAX_LENGTH.last4}
			bind:value={draft.last4}
			error={draft.errors.last4}
		/>
	{/if}
</div>
{#if draft.account}
	<CheckboxField
		label="Everyday account"
		hint="Money moving between everyday accounts doesn't count in your budget."
		bind:checked={draft.isEveryday}
	/>
{/if}
