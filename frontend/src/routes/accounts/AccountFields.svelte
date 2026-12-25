<script lang="ts">
	import { TextField } from '$lib/ui';
	import type { AccountDraft } from './account-draft.svelte';

	let { draft, banks }: { draft: AccountDraft; banks?: string[] } = $props();
</script>

<TextField label="Name" bind:value={draft.name} error={draft.errors.name} />
<div class="ui-form__row">
	<TextField
		label="Bank"
		qualifier="optional"
		class="ui-field--grow"
		suggestions={banks}
		bind:value={draft.bank}
	/>
	<TextField
		label="Last 4 digits"
		qualifier="optional"
		class="ui-field--short"
		mono
		inputmode="numeric"
		bind:value={draft.mask}
		error={draft.errors.mask}
	/>
</div>
