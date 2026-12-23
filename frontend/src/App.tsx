import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { lazy, Suspense } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useParams } from 'react-router-dom'
import { SpendConfirmHost } from './components/AssistantSpending'
import { PageError } from './components/PageError'
import { SignedOutOverlay } from './components/SignedOutOverlay'
import { Loading } from './components/ui'
import { KeepSignedIn } from './lib/keepalive'
import { Home } from './pages/Home'
import { ProjectLayout } from './pages/ProjectLayout'

const AssistantPage = lazy(() => import('./pages/AssistantPage').then((m) => ({ default: m.AssistantPage })))
const AuditPage = lazy(() => import('./pages/AuditPage').then((m) => ({ default: m.AuditPage })))
const BetaReaderPage = lazy(() => import('./pages/BetaReaderPage').then((m) => ({ default: m.BetaReaderPage })))
const BiblePage = lazy(() => import('./pages/BiblePage').then((m) => ({ default: m.BiblePage })))
const CustomizePage = lazy(() => import('./pages/CustomizePage').then((m) => ({ default: m.CustomizePage })))
const EntryPage = lazy(() => import('./pages/EntryPage').then((m) => ({ default: m.EntryPage })))
const HistoryPage = lazy(() => import('./pages/HistoryPage').then((m) => ({ default: m.HistoryPage })))
const InvitePage = lazy(() => import('./pages/InvitePage').then((m) => ({ default: m.InvitePage })))
const KeptPage = lazy(() => import('./pages/KeptPage').then((m) => ({ default: m.KeptPage })))
const ManuscriptPage = lazy(() =>
  import('./pages/ManuscriptPage').then((m) => ({ default: m.ManuscriptPage })),
)
const MediaPage = lazy(() => import('./pages/MediaPage').then((m) => ({ default: m.MediaPage })))
const NamesPage = lazy(() => import('./pages/NamesPage').then((m) => ({ default: m.NamesPage })))
const Overview = lazy(() => import('./pages/Overview').then((m) => ({ default: m.Overview })))
const PacingPage = lazy(() => import('./pages/PacingPage').then((m) => ({ default: m.PacingPage })))
const PeoplePage = lazy(() => import('./pages/PeoplePage').then((m) => ({ default: m.PeoplePage })))
const PicturePage = lazy(() => import('./pages/PicturePage').then((m) => ({ default: m.PicturePage })))
const PlanPage = lazy(() => import('./pages/PlanPage').then((m) => ({ default: m.PlanPage })))
const PremisePage = lazy(() => import('./pages/PremisePage').then((m) => ({ default: m.PremisePage })))
const ReaderGuidePage = lazy(() => import('./pages/ReaderGuidePage').then((m) => ({ default: m.ReaderGuidePage })))
const ReviewDetail = lazy(() => import('./pages/ReviewDetail').then((m) => ({ default: m.ReviewDetail })))
const ReviewQueue = lazy(() => import('./pages/ReviewQueue').then((m) => ({ default: m.ReviewQueue })))
const RevisionInboxPage = lazy(() =>
  import('./pages/RevisionInboxPage').then((m) => ({ default: m.RevisionInboxPage })),
)
const RulesPage = lazy(() => import('./pages/RulesPage').then((m) => ({ default: m.RulesPage })))
const SitePage = lazy(() => import('./pages/SitePage').then((m) => ({ default: m.SitePage })))
const StoryViewsPage = lazy(() => import('./pages/StoryViewsPage').then((m) => ({ default: m.StoryViewsPage })))
const StudioPage = lazy(() => import('./pages/StudioPage').then((m) => ({ default: m.StudioPage })))
const TextPage = lazy(() => import('./pages/TextPage').then((m) => ({ default: m.TextPage })))
const TextsPage = lazy(() => import('./pages/TextsPage').then((m) => ({ default: m.TextsPage })))
const TimelinePage = lazy(() => import('./pages/TimelinePage').then((m) => ({ default: m.TimelinePage })))
const WhatIfAuditPage = lazy(() => import('./pages/WhatIfAuditPage').then((m) => ({ default: m.WhatIfAuditPage })))
const WhatIfPage = lazy(() => import('./pages/WhatIfsPage').then((m) => ({ default: m.WhatIfPage })))
const WhatIfsPage = lazy(() => import('./pages/WhatIfsPage').then((m) => ({ default: m.WhatIfsPage })))
const WorldResearchPage = lazy(() =>
  import('./pages/WorldResearchPage').then((m) => ({ default: m.WorldResearchPage })),
)

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: false, refetchOnWindowFocus: false, staleTime: 5_000 },
  },
})

/** Addresses from before the redesign keep working. */
function Moved({ to }: { to: (params: Record<string, string | undefined>) => string }) {
  return <Navigate to={to(useParams())} replace />
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <KeepSignedIn />
      <SignedOutOverlay />
      <SpendConfirmHost />
      <BrowserRouter>
        <PageError home="/">
          <Suspense fallback={<Loading>Loading…</Loading>}>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/site" element={<SitePage />} />
              <Route path="/invite/:token" element={<InvitePage />} />
              <Route path="/projects/:projectId" element={<ProjectLayout />}>
                <Route index element={<Overview />} />
                <Route path="bible" element={<BiblePage />} />
                <Route path="entries/:entityId" element={<EntryPage />} />
                <Route path="review" element={<ReviewQueue />} />
                <Route path="review/kept" element={<KeptPage />} />
                <Route path="review/:mutationId" element={<ReviewDetail />} />
                <Route path="plan" element={<PlanPage />} />
                <Route path="premise" element={<PremisePage />} />
                <Route path="plan/:planId/write" element={<StudioPage />} />
                <Route path="plan/:planId/guide" element={<ReaderGuidePage />} />
                <Route path="revision-inbox" element={<RevisionInboxPage />} />
                <Route path="pacing" element={<PacingPage />} />
                <Route path="beta-reader" element={<BetaReaderPage />} />
                <Route path="manuscript" element={<ManuscriptPage />} />
                <Route path="world-research" element={<WorldResearchPage />} />
                <Route path="audits/:jobId" element={<AuditPage />} />
                <Route path="rules" element={<RulesPage />} />
                <Route path="timeline" element={<TimelinePage />} />
                <Route path="story-views" element={<StoryViewsPage />} />
                <Route path="what-ifs" element={<WhatIfsPage />} />
                <Route path="what-ifs/:branchId" element={<WhatIfPage />} />
                <Route path="what-ifs/:branchId/audit" element={<WhatIfAuditPage />} />
                <Route path="texts" element={<TextsPage />} />
                <Route path="texts/:sourceId" element={<TextPage />} />
                <Route path="names" element={<NamesPage />} />
                <Route path="history" element={<HistoryPage />} />
                <Route path="customize" element={<CustomizePage />} />
                <Route path="media" element={<MediaPage />} />
                <Route path="pictures/:assetId" element={<PicturePage />} />
                <Route path="assistant" element={<AssistantPage />} />
                <Route path="people" element={<PeoplePage />} />
                <Route path="entities/:entityId" element={<Moved to={(p) => `../entries/${p.entityId}`} />} />
                <Route path="characters/:entityId" element={<Moved to={(p) => `../entries/${p.entityId}`} />} />
                <Route path="mutations" element={<Navigate to="../review" replace />} />
                <Route path="mutations/:mutationId" element={<Moved to={(p) => `../review/${p.mutationId}`} />} />
                <Route path="revisions" element={<Navigate to="../history" replace />} />
                <Route path="schema" element={<Navigate to="../customize" replace />} />
                <Route path="assets" element={<Navigate to="../media" replace />} />
              </Route>
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </PageError>
      </BrowserRouter>
    </QueryClientProvider>
  )
}
