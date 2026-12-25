<script lang="ts">
	import { page } from '$app/state';
	import { Notice, PageHeader } from '$lib/ui';
	import AccountNotFound from '../../AccountNotFound.svelte';
	import { parseId } from '../../data';
	import EditAccountForm from '../../EditAccountForm.svelte';
	import LoadProblem from '../../LoadProblem.svelte';
	import { loadEditPage } from '../../pages';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = $derived(data);

	async function reload() {
		const from = data;
		const next = await loadEditPage(parseId(page.params.id));
		if (data === from) {
			shown = next;
		}
	}
</script>

{#if shown.state === 'not-found'}
	<AccountNotFound />
{:else if shown.state === 'failed'}
	<PageHeader title="Edit account" />
	<LoadProblem reason={shown.reason} onretry={reload} />
{:else}
	<PageHeader title="Edit account" upName={shown.account.name} />
	{#if shown.account.status === 'archived'}
		<Notice>{shown.account.name} is archived. Unarchive it before changing it.</Notice>
	{:else}
		{#key shown}
			<EditAccountForm account={shown.account} banks={shown.banks} />
		{/key}
	{/if}
{/if}
