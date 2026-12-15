from django.db import models


class Book(models.Model):
    title = models.CharField(max_length=100)


def example():
    class Upload(models.Model):
        file = models.FileField(upload_to="uploads/")

        class Meta:
            app_label = "example"

    file_field = Upload._meta.get_field("file")
    file_field.get_directory_name()
    alias = file_field
    alias.get_filename("example.txt")
    instance = Book()
    title = instance._meta.get_field("title")
    title.clean("example", instance)
    Book._meta.get_field("title").to_python("example")
