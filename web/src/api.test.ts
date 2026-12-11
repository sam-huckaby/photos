import { describe, it, expect } from 'vitest'
import { bytes } from './api'
describe('human readable binary capacities', () => {
  it('does not confuse decimal GB with GiB', () => {
    expect(bytes(1024)).toBe('1.0 KiB')
    expect(bytes(1073741824)).toBe('1.0 GiB')
    expect(bytes(0)).toBe('0 B')
  })
})
