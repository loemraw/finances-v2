<script lang="ts">
	import { reload } from '$lib/moves';
	import { Notice, PageHeader } from '$lib/ui';
	import AccountNotFound from '../../AccountNotFound.svelte';
	import EditAccountForm from '../../EditAccountForm.svelte';
	import LoadProblem from '../../LoadProblem.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

{#if data.state === 'not-found'}
	<AccountNotFound />
{:else if data.state === 'failed'}
	<PageHeader title="Edit account" />
	<LoadProblem reason={data.reason} onretry={reload} />
{:else}
	<PageHeader title="Edit account" upName={data.account.name} />
	{#if data.account.status === 'archived'}
		<Notice>{data.account.name} is archived. Unarchive it before changing it.</Notice>
	{:else}
		{#key data}
			<EditAccountForm account={data.account} banks={data.banks} />
		{/key}
	{/if}
{/if}
