<script lang="ts">
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { Notice, PageHeader } from '$lib/ui';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

<PageHeader title="Budgets" />

<BooksProblem problem={data.problem} />
<Notice>Budgets is not built yet.</Notice>
