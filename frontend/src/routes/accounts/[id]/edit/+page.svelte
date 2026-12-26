<script lang="ts">
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { LoadProblem, Notice, PageHeader } from '$lib/ui';
	import AccountNotFound from '../../AccountNotFound.svelte';
	import EditAccountForm from '../../EditAccountForm.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

{#if data.state === 'not-found'}
	<AccountNotFound />
{:else if data.state === 'failed'}
	<PageHeader title="Edit account" />
	<BooksProblem problem={data.problem} />
	{#if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else}
	<PageHeader title="Edit account" upName={data.account.name} />
	<BooksProblem problem={data.problem} />
	{#if data.account.closed !== null}
		<Notice>{data.account.name} is archived. Unarchive it before changing it.</Notice>
	{:else}
		{#key data}
			<EditAccountForm account={data.account} banks={data.banks} categories={data.categories} />
		{/key}
	{/if}
{/if}
