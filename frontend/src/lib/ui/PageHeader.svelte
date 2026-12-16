<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		title: string;
		lead?: string;
		actions?: Snippet;
		class?: string;
	}

	let { title, lead, actions, class: className }: Props = $props();

	const classes = $derived(className ? `ui-page-header ${className}` : 'ui-page-header');
</script>

<div class={classes} data-ui="page-header">
	<div class="ui-page-header__body" data-ui="page-header-body">
		<h1 class="ui-page-header__title" data-ui="page-header-title">{title}</h1>
		{#if lead}
			<p class="ui-page-header__lead" data-ui="page-header-lead">{lead}</p>
		{/if}
	</div>
	{#if actions}
		<div class="ui-page-header__actions" data-ui="page-header-actions">
			{@render actions()}
		</div>
	{/if}
</div>
