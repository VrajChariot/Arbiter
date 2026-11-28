import { useQuery } from '@tanstack/react-query'
import { healthOptions } from './client/@tanstack/react-query.gen'

function App() {
  const { data, error, isPending } = useQuery(healthOptions())

  return (
    <main className="mx-auto max-w-xl p-8 font-sans">
      <h1 className="text-3xl font-bold">FastAPI + React</h1>
      {isPending && <p className="mt-4 text-gray-500">Loading…</p>}
      {error && <p className="mt-4 text-red-600">Error: {String(error)}</p>}
      {data && (
        <p className="mt-4 text-green-700">API status: {data.status}</p>
      )}
    </main>
  )
}

export default App
