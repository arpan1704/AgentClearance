import type { DataSource } from "./api";
import { ComparePage } from "./pages/ComparePage";
import { RunPage } from "./pages/RunPage";
import { RunsPage } from "./pages/RunsPage";
import { TimelinePage } from "./pages/TimelinePage";
import { href, useRoute, type Route } from "./router";
import { DataContext } from "./ui";

export function App({ source }: { source: DataSource }) {
  const route = useRoute();
  return (
    <DataContext.Provider value={source}>
      <header className="topbar">
        <a className="brand" href={href.runs()}>
          AgentClearance
        </a>
        <span className="muted">release gate for tool-using AI agents</span>
      </header>
      <main className="page">
        <Page route={route} />
      </main>
    </DataContext.Provider>
  );
}

function Page({ route }: { route: Route }) {
  switch (route.page) {
    case "runs":
      return <RunsPage />;
    case "run":
      return <RunPage key={route.runId} runId={route.runId} />;
    case "timeline":
      return <TimelinePage runId={route.runId} scenario={route.scenario} trial={route.trial} />;
    case "compare":
      return <ComparePage base={route.base} head={route.head} />;
    case "not_found":
      return (
        <p>
          No page at <span className="mono">{route.path}</span>. <a href={href.runs()}>Back to the runs</a>.
        </p>
      );
  }
}
