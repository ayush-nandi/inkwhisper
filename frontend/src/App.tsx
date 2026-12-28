import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { LibraryPage } from './pages/LibraryPage'
import { LoginPage } from './pages/LoginPage'
import { PdfReaderPage } from './pages/PdfReaderPage'
import { PodcastStudioPage } from './pages/PodcastStudioPage'
import { ReaderPage } from './pages/ReaderPage'
import { SignupPage } from './pages/SignupPage'

function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<LibraryPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="/signup" element={<SignupPage />} />
        <Route path="/reader/:bookId" element={<ReaderPage />} />
        <Route path="/pdf/:bookId" element={<PdfReaderPage />} />
        <Route path="/podcast/:bookId" element={<PodcastStudioPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  )
}

export default App
