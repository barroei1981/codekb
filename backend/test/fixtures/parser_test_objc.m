#import <Foundation/Foundation.h>

@protocol Greeter <NSObject>
- (NSString *)greet:(NSString *)name;
@end

@interface A : NSObject <Greeter>
- (void)f;
- (void)g:(int)value;
- (id)initWithName:(NSString *)name age:(int)age;
+ (A *)make;
- (void)declaredOnly;
@end

@implementation A

- (void)f {
    [self g:1];
    Printer *printer = [[Printer alloc] init];
    [printer output:@"x" times:2];
    helper(3);
}

- (void)g:(int)value {
    [super description];
}

- (id)initWithName:(NSString *)name age:(int)age {
    return self;
}

+ (A *)make {
    return [[A alloc] initWithName:@"a" age:1];
}

- (NSString *)greet:(NSString *)name {
    return name;
}

@end

static void helper(int count) {
    NSLog(@"%d", count);
}

@implementation Printer
- (void)output:(NSString *)text times:(int)count {
}
@end
