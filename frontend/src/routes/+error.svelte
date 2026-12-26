<script lang="ts">
	import { page } from '$app/state';
	import { Notice, PageHeader, Words } from '$lib/ui';

	const statusTitle = $derived(`Error ${page.status}`);
	const errorMessage = $derived(page.error?.message ?? 'The requested page could not be loaded.');
</script>

<PageHeader standalone title={statusTitle} />

<div class="ui-stack">
	<Notice tone="error"><Words text={errorMessage} /></Notice>
	<p>
		<a href="/" class="ui-inline-link">Return to home</a>
	</p>
</div>
