<script lang="ts">
	import { SelectField, TextField } from '$lib/ui';
	import { NEW_BANK, NO_BANK, type AccountDraft } from './account-draft.svelte';
	import { MAX_LENGTH } from './data';

	let { draft }: { draft: AccountDraft } = $props();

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
	<TextField
		label="Last 4 digits"
		qualifier="optional"
		class="ui-field--short"
		mono
		inputmode="numeric"
		maxlength={MAX_LENGTH.mask}
		bind:value={draft.mask}
		error={draft.errors.mask}
	/>
</div>
<TextField
	label="Notes"
	qualifier="optional"
	multiline
	maxlength={MAX_LENGTH.notes}
	bind:value={draft.notes}
/>
