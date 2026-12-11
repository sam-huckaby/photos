package family.huckaby.photos

import org.junit.Assert.assertEquals
import org.junit.Test

class ServerValidationTest {
    @Test fun acceptsPrivateHttpsOrigin() {
        assertEquals("https://photos.example.com", validateServer("https://photos.example.com/"))
    }
    @Test(expected = IllegalArgumentException::class) fun rejectsCleartext() { validateServer("http://example.com") }
    @Test(expected = IllegalArgumentException::class) fun rejectsEmbeddedCredentials() { validateServer("https://token@example.com") }
    @Test(expected = IllegalArgumentException::class) fun rejectsPath() { validateServer("https://example.com/subpath") }
}
