class ApplicationError(Exception):
    pass

class FellowshipNotFoundError(ApplicationError):
    pass

class DuplicateApplicationError(ApplicationError):
    pass

