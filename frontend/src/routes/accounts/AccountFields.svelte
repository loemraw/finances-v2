<script lang="ts">
	import { TextField } from '$lib/ui';
	import type { AccountDraft } from './account-draft.svelte';
	import { MAX_LENGTH } from './data';

	let { draft, banks }: { draft: AccountDraft; banks?: string[] } = $props();
</script>

<TextField
	label="Name"
	maxlength={MAX_LENGTH.name}
	bind:value={draft.name}
	error={draft.errors.name}
/>
<div class="ui-form__row">
	<TextField
		label="Bank"
		qualifier="optional"
		class="ui-field--grow"
		suggestions={banks}
		maxlength={MAX_LENGTH.name}
		bind:value={draft.bank}
	/>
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
