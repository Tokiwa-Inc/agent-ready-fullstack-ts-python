export class LocalRefusal extends Error {
  readonly said: string;

  constructor(said: string, options?: ErrorOptions) {
    super(said, options);
    this.said = said;
  }
}
